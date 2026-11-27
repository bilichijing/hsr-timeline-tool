"""风堇（Hyacine, char_id=1409）技能模块：记忆 / 风 / 治疗。

当前为风堇专用轻量忆灵模型：小伊卡不进入行动队列，仅作为模块状态。
治疗乘区：实际治疗 = 基础治疗 × (1 + outgoing_heal + incoming_heal)，
溢出部分计入“累计治疗数值”。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..buff import Buff, BuffDuration, StackRule
from ..damage import DamageType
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
    # 自动治疗判定快照
    _hp_snapshot: dict[str, float] = {}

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
        talent = get_skill_by_type(char.skills, SkillType.TALENT)
        self.talent_params_cache = talent.params if talent is not None else []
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
        self._read_cloud_trace(sim, char)
        self._read_storm_trace(char)
        self._sync_storm(sim, char)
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

    def _storm_heal_bonus(self, char: CharacterUnit) -> float:
        """暴风停歇提供的治疗量加成（每点超出速度 +1%，有上限）。"""
        if self.trace_storm_heal_per_point <= 0 or self.trace_storm_speed_threshold <= 0:
            return 0.0
        excess = char.final_stats().spd - self.trace_storm_speed_threshold
        excess = max(0.0, min(excess, self.trace_storm_max_excess))
        return excess / self.trace_storm_step * self.trace_storm_heal_per_point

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
            # 速度可能被 buff 改变：重新同步【暴风停歇】的生命上限加成
            self._sync_storm(sim, char)
        self._update_hp_snapshot(sim)

    def on_enemy_act(self, sim: BattleSimulator, enemy: EnemyState, log: ActionLog) -> None:
        self._check_auto_heal(sim)
        self._update_hp_snapshot(sim)

    def on_skill_cast(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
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
        # 阴云莞尔：治疗生命值 ≤ 上限 #2 的目标时治疗量提高 #3
        if (
            self.trace_heal_bonus > 0
            and self.trace_heal_hp_ratio > 0
            and target.current_hp <= target.final_stats().hp * self.trace_heal_hp_ratio
        ):
            amount *= 1.0 + self.trace_heal_bonus
        # 暴风停歇：每超出阈值 1 点速度，治疗量提高 #4（最多计入 #5 点）
        amount *= 1.0 + self._storm_heal_bonus(healer)
        actual, raw = sim.heal(healer, target, amount, source=source)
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
        clear_ratio = _p(params, 2, 0.50)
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

    def _talent_params(self) -> list[float]:
        return self.talent_params_cache

    # ── 雨过天晴 / 秘技生命上限 ───────────────────────
    def _apply_sunny_buffs(self, sim: BattleSimulator, char: CharacterUnit, skill: Skill) -> None:
        self._remove_sunny_buffs(sim)
        self.sunny_turns = int(_p(skill.params, 5, 3))
        self.sunny_limit = max(1, self.sunny_turns)
        self._apply_max_hp_delta(
            sim, char,
            pct=_p(skill.params, 3, 0.15),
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
        self._hp_snapshot = {ally.unit_id: ally.current_hp for ally in sim.characters}
