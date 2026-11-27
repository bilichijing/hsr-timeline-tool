"""风堇（Hyacine, char_id=1409）技能模块：记忆 / 风 / 治疗。

当前为风堇专用轻量忆灵模型：小伊卡不进入行动队列，仅作为模块状态。
治疗乘区：实际治疗 = 基础治疗 × (1 + outgoing_heal + incoming_heal)，
溢出部分计入“累计治疗数值”。

星魂（E1~E6，参数经 `get_rank_param(char.ranks_raw, N, 下标, 默认值)` 读取，
`char.rank >= N` 时生效）：
- E1 呵护黑夜中的烛火：雨过天晴期间我方全体生命上限额外 +50%（与雨过天晴
  自身的 +15% 同乘区加算）；我方角色攻击后回复风堇生命上限 8%（按行动令牌去重）。
- E2 请来我的庭院坐坐：我方目标生命值降低时速度 +30%，持续 2 回合（同名不叠加）。
- E3 出发！向阳的历险：终结技 +2 / 普攻 +1 / 忆灵技 +1（忆灵技等级在
  `character_factory` 里叠加到 `memo_skill_level`）。
- E4 送你一颗橙晖琥珀：强化【暴风停歇】——仍按行迹同一超速计数口径，
  每点超出速度给风堇（及继承其面板的小伊卡）额外 +2% 暴击伤害。
- E5 红霞映入海的背面：战技 +2 / 天赋 +2 / 忆灵天赋 +1（忆灵天赋无对应
  SkillType，仅记录等级；自动治疗数值仍为实测常量）。
- E6 天空…应我的祈愿：忆灵技清空累计治疗数值改为 12%（覆盖忆灵技自身 #2）；
  小伊卡在场时我方全体全属性抗性穿透 +20%（小伊卡离场即移除）。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ..buff import Buff, BuffDuration, StackRule
from ..damage import DamageType
from ..eidolon import get_rank_param, rank_memo_talent_level_bonus
from ..skill import SkillEffect, SkillType, get_skill_by_type
from . import register
from .base import CharacterModule, module_params

if TYPE_CHECKING:
    from ..simulator import ActionLog, BattleSimulator, CharacterUnit, EnemyState, PlayerAction
    from ..skill import Skill
    from ..stats import FinalStats

SKILL_NORMAL = "140901"
SKILL_SKILL = "140902"
SKILL_ULTRA = "140903"
SKILL_TALENT = "140904"
SKILL_TECHNIQUE = "140907"

MEMO_SKILL = "1140901"   # 忆灵技
MEMO_AUTO = "1140903"    # 忆灵天赋：自动治疗
MEMO_SUMMON = "1140905"  # 忆灵天赋：召唤回能

ELEMENT = "Wind"

# 用户确认的自动治疗数值
AUTO_COST_PCT = 0.04
AUTO_HEAL_PCT = 0.02
AUTO_HEAL_FLAT = 20.0

SUNNY_HP_PCT_ID = "hyacine_sunny_hp_pct"
SUNNY_HP_FLAT_ID = "hyacine_sunny_hp_flat"
TECH_HP_PCT_ID = "hyacine_tech_hp_pct"
TECH_HP_FLAT_ID = "hyacine_tech_hp_flat"
TRACE_CRIT_BUFF_ID = "hyacine_trace_cloud_crit"
STORM_HP_PCT_ID = "hyacine_storm_hp_pct"
STORM_HP_FLAT_ID = "hyacine_storm_hp_flat"
# 星魂 buff（E2 速度 / E4 暴击伤害 / E6 抗性穿透）
E2_SPD_BUFF_ID = "hyacine_e2_spd"
E4_CRIT_BUFF_ID = "hyacine_e4_storm_crit"
E6_RES_PEN_BUFF_ID = "hyacine_e6_res_pen"


def _memo_level_params(raw: dict, skill_id: str, level: int) -> list[float]:
    skills = raw.get("skills", {})
    skill = skills.get(skill_id, {})
    level_map = skill.get("level", {}) if isinstance(skill, dict) else {}
    row = level_map.get(str(level)) or level_map.get("1") or {}
    return list(row.get("param_list") or [])


def _p(params: list[float], index: int, default: float) -> float:
    return float(params[index - 1]) if 1 <= index <= len(params) else default


@register
class HyacineModule(CharacterModule):
    CHAR_ID = "1409"

    unit_id: str = ""
    # ── 小伊卡（轻量忆灵）──
    memosprite_alive: bool = False
    memosprite_max_hp: float = 0.0
    memosprite_hp: float = 0.0
    summoned_once: bool = False
    # ── 治疗/增益 ──
    cumulative_healing: float = 0.0
    sunny_turns: int = 0
    sunny_limit: int = 3             # 雨过天晴总回合数（放大招时记录，供头像徽章显示）
    tech_turns: int = 0
    memo_dmg_bonus: float = 0.0      # 天赋：治疗时小伊卡伤害提高
    memo_bonus_stacks: int = 0
    memo_bonus_turns: int = 0
    talent_params_cache: list[float] = []
    # 额外能力【阴云莞尔】：暴击率提高 / 低血量目标治疗加成
    trace_crit_rate: float = 0.0
    trace_heal_hp_ratio: float = 0.0
    trace_heal_bonus: float = 0.0
    # 额外能力【暴风停歇】：高速时生命上限提高 / 每点超出速度提高治疗量
    trace_storm_speed_threshold: float = 0.0
    trace_storm_hp_pct: float = 0.0
    trace_storm_step: float = 1.0
    trace_storm_heal_per_point: float = 0.0
    trace_storm_max_excess: float = 0.0
    storm_active: bool = False
    # ── 星魂状态（参数在 on_battle_start_setup 里按 char.rank 读取）──
    eidolon_rank: int = 0
    e1_hp_pct: float = 0.0           # E1：雨过天晴期间我方全体生命上限额外提高
    e1_heal_pct: float = 0.0         # E1：攻击后回复风堇生命上限的比例
    e2_spd_pct: float = 0.0          # E2：生命值降低时速度提高
    e2_turns: int = 2                # E2：速度 buff 持续回合
    e4_crit_per_point: float = 0.0   # E4：暴风停歇每点超出速度的暴击伤害提高
    e6_clear_ratio: float = 0.0      # E6：忆灵技清空累计治疗数值的比例（0=忆灵技自身 #2）
    e6_res_pen: float = 0.0          # E6：小伊卡在场时我方全体全属性抗性穿透
    memo_talent_level: int = 1       # E5：忆灵天赋等级（仅记录，数值仍为实测常量）
    # E1 攻击后回复按行动令牌去重（一次行动的多段命中只触发一次）
    _e1_heal_tokens: set[int] = set()
    # E5 忆灵天赋等级提示是否还需写入日志（首次风堇技能日志里标注一次）
    memo_talent_note_pending: bool = False
    # 自动治疗判定快照
    _hp_snapshot: dict[str, float] = {}
    # E2 判定基准：{单位ID: 生命值比例}（用比例而非绝对值，避免生命上限 buff 误触发）
    _hp_pct_snapshot: dict[str, float] = {}

    # ── 头像徽章（交互页能量球）────────────────────────────
    # 大招 buff【雨过天晴】剩余回合：绿色圆点（参考不死途追击充能徽章）
    BADGE_COLOR = "#5FC97E"

    def orb_badge(self, sim: BattleSimulator) -> tuple[int, int] | None:
        """头像下方圆点徽章：(雨过天晴剩余回合, 总回合)；未生效时返回 None。"""
        if self.sunny_turns <= 0:
            return None
        return (self.sunny_turns, max(self.sunny_turns, self.sunny_limit))

    # ── 战斗开始 ─────────────────────────────────────
    def on_battle_start_setup(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        self.unit_id = char.unit_id
        self.memosprite_alive = False
        self.memosprite_max_hp = 0.0
        self.memosprite_hp = 0.0
        self.summoned_once = False
        self.cumulative_healing = 0.0
        self.sunny_turns = 0
        self.tech_turns = 0
        self.memo_dmg_bonus = 0.0
        self.memo_bonus_stacks = 0
        self.memo_bonus_turns = 0
        # 生命快照先清空：避免重复 setup 时用上一场战斗的快照误判 E2「生命值降低」
        self._hp_snapshot = {}
        self._hp_pct_snapshot = {}
        talent = get_skill_by_type(char.skills, SkillType.TALENT)
        self.talent_params_cache = talent.params if talent is not None else []
        # 额外能力是**常驻**效果，必须在秘技结算之前读取：
        # 秘技治疗要以"已含【暴风停歇】+20% 生命上限"的面板为基准，并吃它的治疗加成。
        self._read_cloud_trace(sim, char)
        self._read_storm_trace(char)
        # 星魂参数同样要在进战治疗/秘技之前读取（E4 依赖已读取的【暴风停歇】参数；
        # E1 的生命上限加成随【雨过天晴】一起在终结技时生效）
        self._read_eidolon_params(char)
        self._sync_storm_effects(sim, char)
        # 秘技进战：回复我方全体并提高生命上限
        tech = char.skills.get(SKILL_TECHNIQUE)
        if tech is not None:
            params = tech.params
            heal_pct = _p(params, 1, 0.30)
            heal_flat = _p(params, 2, 600.0)
            max_pct = _p(params, 3, 0.20)
            turns = int(_p(params, 4, 2))
            for ally in sim.characters:
                self._heal_ally(sim, char, ally, char.final_stats().hp * heal_pct + heal_flat)
            self._apply_tech_hp_buffs(sim, char, max_pct, turns)
            self.tech_turns = turns
        self._update_hp_snapshot(sim)

    def _read_cloud_trace(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """额外能力【阴云莞尔】：风堇与小伊卡暴击率提高 #1（100%）；

        为当前生命值 ≤ 自身生命上限 #2（50%）的我方目标提供治疗时，
        治疗量提高 #3（25%）。
        小伊卡的暴击率继承自风堇面板，因此只给风堇挂暴击率 buff 即可。
        """
        self.trace_crit_rate = 0.0
        self.trace_heal_hp_ratio = 0.0
        self.trace_heal_bonus = 0.0
        for group in char.skill_trees_raw.values():
            if not isinstance(group, dict):
                continue
            for point in group.values():
                if not isinstance(point, dict) or point.get("point_type") != 3:
                    continue
                if point.get("point_name") != "阴云莞尔":
                    continue
                params = point.get("param_list") or []
                if len(params) >= 1:
                    self.trace_crit_rate = float(params[0])
                if len(params) >= 2:
                    self.trace_heal_hp_ratio = float(params[1])
                if len(params) >= 3:
                    self.trace_heal_bonus = float(params[2])
                break
        if self.trace_crit_rate > 0:
            char.buff_mgr.add(Buff(
                id=TRACE_CRIT_BUFF_ID,
                name="阴云莞尔·暴击率",
                stat="crit_rate",
                value=self.trace_crit_rate,
                duration_type=BuffDuration.PERMANENT,
                duration_count=-1,
                source_unit=char.unit_id,
                stack_rule=StackRule.NO_STACK_SAME_NAME,
            ))

    def _read_storm_trace(self, char: CharacterUnit) -> None:
        """额外能力【暴风停歇】：速度 > #1 时，风堇与小伊卡生命上限提高 #2；

        之后每超出 #3 点速度，风堇与小伊卡提供的治疗量提高 #4，
        最多计入 #5 点超出的速度。
        """
        self.trace_storm_speed_threshold = 0.0
        self.trace_storm_hp_pct = 0.0
        self.trace_storm_step = 1.0
        self.trace_storm_heal_per_point = 0.0
        self.trace_storm_max_excess = 0.0
        self.storm_active = False
        for group in char.skill_trees_raw.values():
            if not isinstance(group, dict):
                continue
            for point in group.values():
                if not isinstance(point, dict) or point.get("point_type") != 3:
                    continue
                if point.get("point_name") != "暴风停歇":
                    continue
                params = point.get("param_list") or []
                if len(params) >= 1:
                    self.trace_storm_speed_threshold = float(params[0])
                if len(params) >= 2:
                    self.trace_storm_hp_pct = float(params[1])
                if len(params) >= 3:
                    self.trace_storm_step = max(1.0, float(params[2]))
                if len(params) >= 4:
                    self.trace_storm_heal_per_point = float(params[3])
                if len(params) >= 5:
                    self.trace_storm_max_excess = float(params[4])
                break

    def _read_eidolon_params(self, char: CharacterUnit) -> None:
        """读取星魂参数（E1~E6）；未激活的星魂对应值归零，避免残留。

        param_list 是 0 基：星魂文案 #1 → 下标 0。
        """
        self.eidolon_rank = max(0, min(6, int(getattr(char, "rank", 0))))
        ranks = char.ranks_raw
        if self.eidolon_rank >= 1:
            # E1 #1：雨过天晴期间我方全体生命上限额外提高（50%）
            self.e1_hp_pct = get_rank_param(ranks, 1, 0, 0.50)
            # E1 #2：攻击后回复风堇生命上限的比例（8%）
            self.e1_heal_pct = get_rank_param(ranks, 1, 1, 0.08)
        else:
            self.e1_hp_pct = 0.0
            self.e1_heal_pct = 0.0
        if self.eidolon_rank >= 2:
            # E2 #1 速度提高（30%）、#2 持续回合（2）
            self.e2_spd_pct = get_rank_param(ranks, 2, 0, 0.30)
            self.e2_turns = max(1, int(get_rank_param(ranks, 2, 1, 2)))
        else:
            self.e2_spd_pct = 0.0
            self.e2_turns = 2
        # E4 #1（每超过 1 点速度）与行迹 #3 是同一计数口径，统一用 trace_storm_step；
        # 这里只读 #2（每点超出速度的暴击伤害提高，2%）
        self.e4_crit_per_point = (
            get_rank_param(ranks, 4, 1, 0.02) if self.eidolon_rank >= 4 else 0.0
        )
        if self.eidolon_rank >= 6:
            # E6 #1：忆灵技清空累计治疗数值改为该比例（12%）
            self.e6_clear_ratio = get_rank_param(ranks, 6, 0, 0.12)
            # E6 #2：小伊卡在场时我方全体全属性抗性穿透提高（20%）
            self.e6_res_pen = get_rank_param(ranks, 6, 1, 0.20)
        else:
            self.e6_clear_ratio = 0.0
            self.e6_res_pen = 0.0
        # E5 忆灵天赋等级 = 1 + 星魂「忆灵天赋等级+N」（上限 10 级）。
        # 忆灵天赋没有对应的 SkillType；且自动治疗数值来自实测常量、不随等级变化，
        # 因此只记录等级（首次风堇技能日志中说明），不改变治疗数值。
        self.memo_talent_level = max(
            1, min(10, 1 + rank_memo_talent_level_bonus(ranks, self.eidolon_rank))
        )
        self.memo_talent_note_pending = self.memo_talent_level > 1
        self._e1_heal_tokens = set()

    def _storm_excess_points(self, char: CharacterUnit) -> int:
        """【暴风停歇】的"超出速度整点数"（E4 与行迹共用同一计数口径）。

        速度 > #1（200）起算，每超出 #3（1）点记 1 点，只计整点
        （266.6 速 → 66 点），并按 #5（200 点）封顶。E4 文案未写明上限，
        这里沿用行迹的同一计数规则（保守实现，不额外放宽封顶值）。
        """
        if self.trace_storm_speed_threshold <= 0 or self.trace_storm_max_excess <= 0:
            return 0
        excess = char.final_stats().spd - self.trace_storm_speed_threshold
        excess = max(0.0, min(excess, self.trace_storm_max_excess))
        # 先按"每 #3 点"折成整点（+1e-9 吸收浮点误差）
        return math.floor(excess / self.trace_storm_step + 1e-9)

    def _storm_heal_bonus(self, char: CharacterUnit) -> float:
        """暴风停歇提供的治疗量加成（每点超出速度 +1%，有上限）。

        "每超出 1 点速度" 只计**整点**：超出 66.6 点只算 66 点（向下取整），
        即 266.6 速 → +66%，而不是 +66.6%。
        """
        if self.trace_storm_heal_per_point <= 0:
            return 0.0
        return self._storm_excess_points(char) * self.trace_storm_heal_per_point

    def _sync_storm_effects(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """按当前速度同步【暴风停歇】的生命上限加成与 E4 暴击伤害加成。"""
        self._sync_storm(sim, char)
        self._sync_storm_crit(char)

    def _sync_storm_crit(self, char: CharacterUnit) -> None:
        """E4：暴风停歇获得强化——每点超出速度给风堇 +2% 暴击伤害。

        小伊卡的暴击伤害继承风堇面板（`memosprite_stats`），因此只挂风堇即可。
        速度变化时直接改已有 buff 的 value：`BuffManager.add()` 对同名 buff
        取较大值，无法用重新挂载来下调。
        """
        if self.e4_crit_per_point <= 0:
            return
        value = self._storm_excess_points(char) * self.e4_crit_per_point
        existing = next(
            (b for b in char.buff_mgr.buffs if b.id == E4_CRIT_BUFF_ID), None
        )
        if value <= 0:
            char.buff_mgr.remove(E4_CRIT_BUFF_ID)
            return
        if existing is not None:
            existing.value = value
            return
        char.buff_mgr.add(Buff(
            id=E4_CRIT_BUFF_ID,
            name="送你一颗橙晖琥珀·暴击伤害",
            stat="crit_dmg",
            value=value,
            duration_type=BuffDuration.PERMANENT,
            duration_count=-1,
            source_unit=char.unit_id,
            stack_rule=StackRule.NO_STACK_SAME_NAME,
        ))

    def heal_bonus_extra(self, sim: BattleSimulator) -> float:
        """面板「治疗量加成」显示的额外值：【暴风停歇】按超速点数提供的治疗加成。

        该加成不进 `final_stats().outgoing_heal`，而是在 `_heal_ally` 里以
        `sim.heal(..., extra_heal_bonus=)` 同乘区加算；UI 把它与面板治疗量加成相加展示。
        """
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return 0.0
        return self._storm_heal_bonus(char)

    def _sync_storm(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """按当前速度同步【暴风停歇】的生命上限加成（风堇 + 小伊卡同享）。"""
        if self.trace_storm_hp_pct <= 0:
            return
        active = char.final_stats().spd > self.trace_storm_speed_threshold
        if active == self.storm_active:
            return
        self.storm_active = active
        # 只作用于风堇自己（小伊卡生命上限按风堇的 50% 继承，因此自动同步）
        self._apply_max_hp_delta(
            sim, char,
            pct=self.trace_storm_hp_pct if active else 0.0,
            flat=0.0,
            pct_id=STORM_HP_PCT_ID,
            flat_id=STORM_HP_FLAT_ID,
            turns=0,
            removing=not active,
            targets=[char],
            name="生命上限提高（暴风停歇）",
        )

    # ── 回合/行动判定 ─────────────────────────────────
    def on_turn_start(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        self._check_auto_heal(sim)
        if char.unit_id == self.unit_id:
            if self.tech_turns > 0:
                self.tech_turns -= 1
                if self.tech_turns <= 0:
                    self._remove_tech_hp_buffs(sim)
            if self.sunny_turns > 0:
                self.sunny_turns -= 1
                if self.sunny_turns <= 0:
                    self._remove_sunny_buffs(sim)
            # 速度可能被 buff 改变：重新同步【暴风停歇】的生命上限 / E4 暴击伤害
            self._sync_storm_effects(sim, char)
        self._update_hp_snapshot(sim)

    def on_enemy_act(self, sim: BattleSimulator, enemy: EnemyState, log: ActionLog) -> None:
        self._check_auto_heal(sim)
        self._update_hp_snapshot(sim)

    def on_attack_hit(
        self,
        sim: BattleSimulator,
        attacker: CharacterUnit,
        skill: Skill | None,
        target: EnemyState,
        effect: SkillEffect,
        damage: float,
        log: ActionLog | None,
        action_token: int,
    ) -> None:
        """E1：风堇处于【雨过天晴】时，我方目标攻击后回复风堇生命上限 #2（8%）。

        按行动令牌去重：一次行动的多段命中只回复一次（`action_token` 是分发时
        冻结的令牌；读 `sim.action_token` 会在追击链里误判）。
        """
        if self.e1_heal_pct <= 0 or self.sunny_turns <= 0:
            return
        if action_token in self._e1_heal_tokens:
            return
        self._e1_heal_tokens.add(action_token)
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return
        # 回复量 = 风堇当前生命上限 × #2；`_heal_ally` 会自动叠加治疗加成并计入累计治疗
        amount = char.final_stats().hp * self.e1_heal_pct
        # source 用默认 "hyacine"：这仍是一次风堇提供的治疗（遗器 125【甘霖】等按
        # "风堇/忆灵为我方目标治疗"判定的效果会正常响应）
        self._heal_ally(sim, char, attacker, amount)
        note = f"星魂1·攻击后回复（{self.e1_heal_pct * 100:.0f}%生命上限）"
        if log is not None:
            log.notes = f"{log.notes} {note}".strip() if log.notes else note

    def on_skill_cast(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        if char.unit_id == self.unit_id:
            # E5：忆灵天赋等级只在首次风堇技能日志里提示（数值仍为实测常量）
            self._note_memo_talent_level(log)
        skill_id = str(skill.id)
        if skill_id == SKILL_NORMAL:
            if skill.effects:
                skill.effects[0].base_stat = "hp"
        elif skill_id in (SKILL_SKILL, SKILL_ULTRA):
            # 治疗/辅助技能无直伤，清空误解析 effects
            skill.effects = []
            # 治疗与【雨过天晴】在"施放时"生效（先治疗、后上 buff，与技能描述顺序一致）。
            # 必须放在 on_skill_cast：其他角色的 on_skill_end（如缇宝看到队友终结技后
            # 的天赋追击）此时已能看到提高后的生命上限。
            if skill_id == SKILL_SKILL:
                self._cast_skill_heal(sim, char, skill, log)
            else:
                self._cast_ultra(sim, char, skill, log)

    def on_post_skill(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        # 速度可能被本次行动改变（如遗器 125【甘霖】提速）→ 行动结束即同步暴风停歇的
        # 生命上限与 E4 暴击伤害，不等下一个自身回合；
        # 放在自动治疗判定之前，使本次结算的后续治疗也用更新后的面板。
        if char.unit_id == self.unit_id:
            self._sync_storm_effects(sim, char)
        # 任意行动后自动治疗判定
        self._check_auto_heal(sim)
        self._update_hp_snapshot(sim)
        # 雨过天晴：风堇技能完全结算后，小伊卡立即获得额外回合并放忆灵技
        if (
            char.unit_id == self.unit_id
            and self.sunny_turns > 0
            and self.memosprite_alive
        ):
            self._execute_memo_skill(sim, char)

    # ── 本体技能 ─────────────────────────────────────
    def _cast_skill_heal(self, sim: BattleSimulator, char: CharacterUnit, skill: Skill, log: ActionLog) -> None:
        self._summon_memosprite(sim, char)
        params = skill.params
        ally_pct = _p(params, 1, 0.04)
        ally_flat = _p(params, 2, 40.0)
        memo_pct = _p(params, 3, 0.05)
        memo_flat = _p(params, 4, 50.0)
        for ally in sim.characters:
            self._heal_ally(sim, char, ally, char.final_stats().hp * ally_pct + ally_flat)
        self._heal_memosprite(sim, char, char.final_stats().hp * memo_pct + memo_flat)
        log.notes = (log.notes + " 治疗" if log.notes else "治疗")
        self._update_hp_snapshot(sim)

    def _cast_ultra(self, sim: BattleSimulator, char: CharacterUnit, skill: Skill, log: ActionLog) -> None:
        self._summon_memosprite(sim, char)
        params = skill.params
        ally_pct = _p(params, 1, 0.05)
        ally_flat = _p(params, 2, 50.0)
        memo_pct = _p(params, 6, 0.06)
        memo_flat = _p(params, 7, 60.0)
        for ally in sim.characters:
            self._heal_ally(sim, char, ally, char.final_stats().hp * ally_pct + ally_flat)
        self._heal_memosprite(sim, char, char.final_stats().hp * memo_pct + memo_flat)
        self._apply_sunny_buffs(sim, char, skill)
        log.notes = (log.notes + " 治疗·雨过天晴" if log.notes else "治疗·雨过天晴")
        self._update_hp_snapshot(sim)

    # ── 治疗 ─────────────────────────────────────────
    def _heal_ally(
        self,
        sim: BattleSimulator,
        healer: CharacterUnit,
        target: CharacterUnit,
        amount: float,
        *,
        source: str = "hyacine",
    ) -> None:
        # 【暴风停歇】与【阴云莞尔】都是"治疗量提高"，与面板治疗量加成 / 受治疗加成
        # **同乘区加算**（传 extra_heal_bonus，不是对 amount 乘算）。
        extra_heal_bonus = self._storm_heal_bonus(healer)
        # 阴云莞尔：治疗生命值 ≤ 上限 #2 的目标时治疗量提高 #3
        if (
            self.trace_heal_bonus > 0
            and self.trace_heal_hp_ratio > 0
            and target.current_hp <= target.final_stats().hp * self.trace_heal_hp_ratio
        ):
            extra_heal_bonus += self.trace_heal_bonus
        actual, raw = sim.heal(
            healer, target, amount, source=source,
            extra_heal_bonus=extra_heal_bonus,
        )
        self._record_healing(raw)

    def _heal_memosprite(self, sim: BattleSimulator, healer: CharacterUnit, amount: float) -> None:
        if not self.memosprite_alive:
            return
        raw = max(0.0, amount) * (1.0 + healer.final_stats().outgoing_heal)
        actual = min(raw, max(0.0, self.memosprite_max_hp - self.memosprite_hp))
        self.memosprite_hp = max(0.0, min(self.memosprite_max_hp, self.memosprite_hp + actual))
        self._record_healing(raw)

    def _record_healing(self, raw: float) -> None:
        if raw <= 0:
            return
        self.cumulative_healing += raw
        talent = self._talent_params()
        if not talent:
            return
        inc = _p(talent, 3, 0.40)
        turns = int(_p(talent, 4, 2))
        max_stacks = int(_p(talent, 5, 3))
        self.memo_bonus_stacks = min(max_stacks, self.memo_bonus_stacks + 1)
        self.memo_bonus_turns = turns
        self.memo_dmg_bonus = self.memo_bonus_stacks * inc

    # ── 小伊卡 ───────────────────────────────────────
    def _summon_memosprite(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        if self.memosprite_alive:
            return
        talent = self._talent_params()
        inherit = _p(talent, 1, 0.50)
        self.memosprite_max_hp = char.final_stats().hp * inherit
        self.memosprite_hp = self.memosprite_max_hp
        self.memosprite_alive = True
        # E6：小伊卡在场 → 我方全体全属性抗性穿透提高
        self._sync_e6_res_pen(sim)
        # 被召唤时回能；首次召唤额外回能
        params = _memo_level_params(char.memosprite_raw, MEMO_SUMMON, 1)
        energy = _p(params, 1, 15.0)
        if not self.summoned_once:
            energy += _p(params, 2, 30.0)
            self.summoned_once = True
        # 召唤回能：暂存到本次行动动画播到一半时发放
        sim.defer_energy(char, energy)

    def _execute_memo_skill(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        if not self.memosprite_alive or not sim.enemies:
            return
        params = _memo_level_params(char.memosprite_raw, MEMO_SKILL, char.memo_skill_level)
        ratio = _p(params, 1, 0.10)
        # 忆灵技自身 #2（50%）清空累计治疗数值；E6 改为 #1（12%）
        clear_ratio = (
            self.e6_clear_ratio if self.e6_clear_ratio > 0 else _p(params, 2, 0.50)
        )
        base_value = self.cumulative_healing * ratio
        # 忆灵技是独立的一次攻击行动：开启新行动令牌，使"按行动计"的效果
        # （缇宝 A4 回能、不死途天赋、千冶充能等）把它与风堇本体的行动分开计数
        sim.begin_new_action()
        memo_token = sim.action_token
        log = sim.make_follow_up_log(
            char, sim.enemies[0],
            notes="小伊卡·乌云乌云快走开！",
            action_type="memo_skill",
        )
        log.actor_id = f"{char.unit_id}_memo"
        log.actor_name = "小伊卡"
        # 忆灵技"施放时"先通知光锥（如 23042 的敌方易伤），
        # 使本体伤害、它触发的追击、以及附加伤害都能吃到该易伤
        lc_module = sim.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            sim._dispatch_lightcone_hook(
                lc_module, "on_memo_skill_cast", sim, char, log
            )
        stats = self.memosprite_stats(sim) or char.final_stats()
        effect = SkillEffect(
            damage_type=DamageType.NORMAL,
            multiplier=1.0,
            fixed_base_value=base_value,
            toughness_damage=0,
            element=ELEMENT,
        )
        for enemy in sim.enemies:
            sim.deal_damage(
                char, enemy, effect,
                skill_type=SkillType.MEMO_DNSKILL,
                log=log, stats=stats,
            )
        # 通知光锥：忆灵技完整结算完成（额外伤害/敌方易伤等）
        lc_module = sim.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            sim._dispatch_lightcone_hook(lc_module, "on_memo_skill_end", sim, char, log)
        # 忆灵技是独立行动：通知其他模块做"攻击后"收尾（如缇宝结界附加伤害）；
        # 显式传本次忆灵技的令牌（忆灵技期间可能触发了追击、令牌已前进）
        sim.flush_extra_action(char, log, memo_token)
        self.cumulative_healing *= max(0.0, 1.0 - clear_ratio)
        # 小伊卡技能后，自身持续效果回合 -1
        if self.memo_bonus_turns > 0:
            self.memo_bonus_turns -= 1
            if self.memo_bonus_turns <= 0:
                self.memo_bonus_stacks = 0
                self.memo_dmg_bonus = 0.0
        # 忆灵技行动后再次判定自动治疗
        self._check_auto_heal(sim)
        self._update_hp_snapshot(sim)

    def memosprite_stats(self, sim: BattleSimulator) -> FinalStats | None:
        """小伊卡的伤害面板快照（忆灵技本体与光锥"忆灵附加伤害"共用）。

        忆灵伤害 = 忆灵技基础值 × 各乘区；面板继承风堇（暴击率 / 暴击伤害 /
        增伤 / 抗性穿透），并叠加天赋层数提供的增伤（`memo_dmg_bonus`）；
        生命上限取小伊卡自身生命上限。小伊卡不在场时返回 None。
        """
        if not self.memosprite_alive:
            return None
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return None
        stats = char.final_stats()
        stats.hp = self.memosprite_max_hp
        stats.dmg_bonus += self.memo_dmg_bonus
        return stats

    def memosprite_panel(self, sim: BattleSimulator) -> dict[str, float | str | bool] | None:
        """忆灵（小伊卡）面板数据（UI「忆灵面板」展示用）。

        返回 None 表示当前没有在场的忆灵（未召唤或已离场）。
        """
        if not self.memosprite_alive:
            return None
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return None
        stats = self.memosprite_stats(sim)
        if stats is None:
            return None
        params = _memo_level_params(char.memosprite_raw, MEMO_SKILL, char.memo_skill_level)
        ratio = _p(params, 1, 0.10)
        talent = self._talent_params()
        return {
            "name": "小伊卡",
            "element": "风",
            "owner": char.name,
            "alive": True,
            "max_hp": self.memosprite_max_hp,
            "hp": self.memosprite_hp,
            "speed": 0.0,
            "crit_rate": min(stats.crit_rate, 1.0),   # 面板显示上限 100%
            "crit_dmg": stats.crit_dmg,
            "dmg_bonus": stats.dmg_bonus,
            "res_pen": stats.res_pen,
            "memo_dmg_bonus": self.memo_dmg_bonus,
            "memo_bonus_stacks": self.memo_bonus_stacks,
            "memo_bonus_turns": self.memo_bonus_turns,
            "sunny_turns": self.sunny_turns,
            "sunny_limit": self.sunny_limit,
            "cumulative_healing": self.cumulative_healing,
            "skill_ratio": ratio,
            "skill_base": self.cumulative_healing * ratio,
            "talent_ratio": _p(talent, 3, 0.40) if talent else 0.40,
            "talent_max_stacks": int(_p(talent, 5, 3)) if talent else 3,
        }

    def _check_auto_heal(self, sim: BattleSimulator) -> None:
        # E2：先用"降低前"的生命快照判定生命值降低的我方目标（必须早于自动治疗回复）
        self._check_hp_drop(sim)
        if not self.memosprite_alive:
            self._update_hp_snapshot(sim)
            return
        lowered = [
            ally for ally in sim.characters
            if ally.unit_id in self._hp_snapshot
            and ally.current_hp < self._hp_snapshot[ally.unit_id]
        ]
        if not lowered:
            self._update_hp_snapshot(sim)
            return
        # 一次判定只消耗一次小伊卡生命
        self.memosprite_hp -= self.memosprite_max_hp * AUTO_COST_PCT
        if self.memosprite_hp <= 0:
            self.memosprite_hp = 0.0
            self.memosprite_alive = False
            # E6：小伊卡离场 → 移除我方全体的抗性穿透 buff
            self._sync_e6_res_pen(sim)
            self._update_hp_snapshot(sim)
            return
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return
        amount = char.final_stats().hp * AUTO_HEAL_PCT + AUTO_HEAL_FLAT
        for ally in lowered:
            self._heal_ally(sim, char, ally, amount, source="memosprite")
        # 雨过天晴：无论本次判定有多少目标降低，我方全体额外回复一次
        if self.sunny_turns > 0:
            for ally in sim.characters:
                self._heal_ally(sim, char, ally, amount, source="memosprite")
        self._update_hp_snapshot(sim)

    def _check_hp_drop(self, sim: BattleSimulator) -> None:
        """E2：我方目标生命值降低时，使其速度提高 #1（30%）持续 #2（2）回合。

        检测点是现有生命快照机制（`_check_auto_heal` / `_update_hp_snapshot`），
        但基准用**生命值比例**（current_hp / 生命上限）而不是绝对值：
        `_apply_max_hp_delta()` 在生命上限 buff 变化时保持当前生命比例，
        绝对值会随上限一起降低；若按绝对值判定，会出现
        "【暴风停歇】因 E2 提速生效/失效 → 生命上限变化 → 再次触发 E2"的自激循环。
        真正的伤害 / 生命消耗都会降低生命比例，因此按比例判定不会漏触发。

        持续时间用 `TURNS_SELF_END`：生命降低通常发生在此人自己的回合之外
        （敌方攻击 / 队友代价扣血），这样 2 回合能覆盖此人接下来的 2 个完整回合；
        若用 `TURNS_SELF_START`，会在第 2 个回合开始时就把剩余回合扣到 0，
        实际只吃到约 1 个回合。`BuffManager` 的 `applied_in_self_turn` 规则还会
        让"在自己回合内获得"的 buff 跳过当回合结束的首次扣减。
        同名不叠加：重复降低只刷新剩余回合（`NO_STACK_SAME_NAME`）。
        """
        active = self.e2_spd_pct > 0
        for ally in sim.characters:
            ratio = self._hp_ratio(ally)
            old_ratio = self._hp_pct_snapshot.get(ally.unit_id)
            self._hp_pct_snapshot[ally.unit_id] = ratio
            if not active or old_ratio is None or ratio >= old_ratio - 1e-9:
                continue
            ally.buff_mgr.add(Buff(
                id=E2_SPD_BUFF_ID,
                name="请来我的庭院坐坐·速度",
                stat="spd_pct",
                value=self.e2_spd_pct,
                duration_type=BuffDuration.TURNS_SELF_END,
                duration_count=self.e2_turns,
                # 以持有者自身为来源，buff 才会在该角色自己的回合结束计时
                source_unit=ally.unit_id,
                stack_rule=StackRule.NO_STACK_SAME_NAME,
            ))

    @staticmethod
    def _hp_ratio(ally: CharacterUnit) -> float:
        """角色当前生命值比例（生命上限为 0 时按满血处理）。"""
        max_hp = ally.final_stats().hp
        return ally.current_hp / max_hp if max_hp > 0 else 1.0

    def _sync_e6_res_pen(self, sim: BattleSimulator) -> None:
        """E6：小伊卡在场时我方全体全属性抗性穿透 +20%；离场/未召唤时移除。"""
        if self.e6_res_pen <= 0:
            return
        for ally in sim.characters:
            if self.memosprite_alive:
                ally.buff_mgr.add(Buff(
                    id=E6_RES_PEN_BUFF_ID,
                    name="天空…应我的祈愿·抗性穿透",
                    stat="res_pen",
                    value=self.e6_res_pen,
                    duration_type=BuffDuration.PERMANENT,
                    duration_count=-1,
                    source_unit=self.unit_id,
                    stack_rule=StackRule.NO_STACK_SAME_NAME,
                ))
            else:
                ally.buff_mgr.remove(E6_RES_PEN_BUFF_ID)

    def _note_memo_talent_level(self, log: ActionLog) -> None:
        """E5：忆灵天赋等级只记录、不改变数值，首次风堇技能日志里说明一次。"""
        if not self.memo_talent_note_pending:
            return
        self.memo_talent_note_pending = False
        note = (
            f"忆灵天赋等级 {self.memo_talent_level}"
            "（自动治疗数值仍为实测常量，不随等级变化）"
        )
        log.notes = f"{log.notes} {note}".strip() if log.notes else note

    def _talent_params(self) -> list[float]:
        return self.talent_params_cache

    # ── 雨过天晴 / 秘技生命上限 ───────────────────────
    def _apply_sunny_buffs(self, sim: BattleSimulator, char: CharacterUnit, skill: Skill) -> None:
        self._remove_sunny_buffs(sim)
        self.sunny_turns = int(_p(skill.params, 5, 3))
        self.sunny_limit = max(1, self.sunny_turns)
        # E1：雨过天晴期间我方全体生命上限额外提高 #1（50%）。它和雨过天晴自身的
        # #3（15%）是同一乘区的加算（合并到同一个 buff、同一持续时间），
        # 因此 10000 基础生命 → 10000×(1+秘技20%+雨过天晴65%)+150。
        sunny_hp_pct = _p(skill.params, 3, 0.15) + self.e1_hp_pct
        self._apply_max_hp_delta(
            sim, char,
            pct=sunny_hp_pct,
            flat=_p(skill.params, 4, 150.0),
            pct_id=SUNNY_HP_PCT_ID,
            flat_id=SUNNY_HP_FLAT_ID,
            turns=self.sunny_turns,
            name="生命上限提高（雨过天晴）",
        )

    def _apply_tech_hp_buffs(self, sim: BattleSimulator, char: CharacterUnit, pct: float, turns: int) -> None:
        self._apply_max_hp_delta(
            sim, char,
            pct=pct, flat=0.0,
            pct_id=TECH_HP_PCT_ID, flat_id=TECH_HP_FLAT_ID, turns=turns,
            name="生命上限提高（秘技）",
        )

    def _remove_tech_hp_buffs(self, sim: BattleSimulator) -> None:
        self.tech_turns = 0
        self._apply_max_hp_delta(
            sim,
            next((c for c in sim.characters if c.unit_id == self.unit_id), None),
            pct=0.0, flat=0.0,
            pct_id=TECH_HP_PCT_ID, flat_id=TECH_HP_FLAT_ID, turns=0,
            removing=True,
        )

    def _remove_sunny_buffs(self, sim: BattleSimulator) -> None:
        self.sunny_turns = 0
        self._apply_max_hp_delta(
            sim,
            next((c for c in sim.characters if c.unit_id == self.unit_id), None),
            pct=0.0, flat=0.0,
            pct_id=SUNNY_HP_PCT_ID, flat_id=SUNNY_HP_FLAT_ID, turns=0,
            removing=True,
        )

    def _apply_max_hp_delta(
        self,
        sim: BattleSimulator,
        owner: CharacterUnit | None,
        *,
        pct: float,
        flat: float,
        pct_id: str,
        flat_id: str,
        turns: int,
        removing: bool = False,
        targets: list[CharacterUnit] | None = None,
        name: str = "生命上限提高",
    ) -> None:
        """给目标（默认我方全体）挂/撤生命上限 buff，并保持当前生命比例。"""
        if owner is None:
            return
        allies = list(targets) if targets is not None else list(sim.characters)
        # 先记录旧 max 与旧血量比例，再移除旧 buff，保证生命上限变化时血量比例不变
        old_ratios = {
            ally.unit_id: (ally.current_hp / ally.final_stats().hp if ally.final_stats().hp > 0 else 1.0)
            for ally in allies
        }
        for ally in allies:
            ally.buff_mgr.remove(pct_id)
            ally.buff_mgr.remove(flat_id)
        old_memo_ratio = (
            self.memosprite_hp / self.memosprite_max_hp
            if self.memosprite_max_hp > 0 else 1.0
        )
        if pct or flat:
            for ally in allies:
                ratio = old_ratios[ally.unit_id]
                # 只挂非零项：避免面板出现"生命上限提高 0"这类无效条目
                if pct:
                    ally.buff_mgr.add(Buff(
                        id=pct_id, name=name, stat="hp_pct", value=pct,
                        duration_type=BuffDuration.PERMANENT,
                        duration_count=-1, source_unit=owner.unit_id,
                        stack_rule=StackRule.NO_STACK_SAME_NAME,
                    ))
                if flat:
                    ally.buff_mgr.add(Buff(
                        id=flat_id, name=f"{name}（固定值）", stat="hp_flat",
                        value=flat,
                        duration_type=BuffDuration.PERMANENT,
                        duration_count=-1, source_unit=owner.unit_id,
                        stack_rule=StackRule.NO_STACK_SAME_NAME,
                    ))
                new_max = ally.final_stats().hp
                ally.current_hp = new_max * ratio
        else:
            # 移除生命上限 buff：同样保持剩余生命比例
            for ally in allies:
                new_max = ally.final_stats().hp
                ally.current_hp = new_max * old_ratios[ally.unit_id]
        # 小伊卡生命上限跟随风堇最终生命上限
        if self.memosprite_alive:
            talent = self._talent_params()
            inherit = _p(talent, 1, 0.50) if talent else 0.50
            self.memosprite_max_hp = owner.final_stats().hp * inherit
            self.memosprite_hp = self.memosprite_max_hp * old_memo_ratio

    def _update_hp_snapshot(self, sim: BattleSimulator) -> None:
        # E2：快照更新前的检测点（覆盖只调用本方法的位置，如技能治疗之后）
        self._check_hp_drop(sim)
        self._hp_snapshot = {ally.unit_id: ally.current_hp for ally in sim.characters}
