"""缇宝（Tribbie）技能模块。char_id=1403，同谐 / 量子 / 5 星。

机制：
- 【神启】：战技/秘技进战获得，持续 #2（3）回合（自身回合开始 -1）。
  神启期间我方全体目标全属性抗性穿透提高 #1（12%）。
- 【结界】（终结技 140303）：开启结界并对敌方全体造成 #1 生命上限量子伤害。
  结界期间敌方目标受到的伤害提高 #2（15%）；我方目标攻击（按行动计）后，
  对被攻击目标中当前生命值最高的目标造成 1 次 #3（6%）生命上限量子附加伤害。
  附加伤害并入触发它的那次行动（不单独成行动、不建独立日志），攻击类型为
  【附加伤害】（SkillType.ADDED，不属于普攻/战技/终结技/追加攻击），
  伤害来源为缇宝。结界持续 #4（2）回合（自身回合开始 -1）。
- 【天赋】（140304）：我方其他角色施放终结技后，缇宝发动追加攻击，
  对敌方全体造成 #1（9%）生命上限量子伤害。该效果每个角色最多触发 1 次，
  缇宝施放终结技时重置其他角色可触发次数。
- 行迹额外能力（point_type=3，on_battle_start 读取）：
  - 【长翅膀的玻璃球】：结界期间缇宝生命上限提高，提高数值 = 我方全体
    角色生命上限之和的 #1（9%）。
  - 【岔路旁的小石子】：战斗开始时缇宝恢复 #1（30）点能量；我方其他目标
    攻击后（按行动计）每击中 1 个目标使缇宝恢复 #2（1.5）点能量。
  - 【城墙外的羊羔儿】：施放天赋的追加攻击后，缇宝造成的伤害提高
    #1（72%），最多 #2（3）层，持续 #3（3）回合（自身回合开始 -1）。

技能（nanoka ID，参数经 skill.params 读取，#N → params[N-1]）：
- 140301 普攻「一百层的小火箭」：#1 主目标 15% 生命上限、#2 相邻目标 7.5%
- 140302 战技「礼物都去哪儿了」：#1 抗性穿透 12%、#2 神启持续 3 回合
- 140303 终结技「猜猜这里住着谁」：#1 全体伤害 15%、#2 敌方受伤提高 15%、
  #3 附加伤害 6%、#4 结界持续 2 回合
- 140304 天赋「好忙好忙的缇宝」：#1 追加攻击倍率 9%
- 140307 秘技「开心你就拍拍手」：进战获得【神启】#1（3）回合

未建模（TODO）：
- 结界期间缇宝生命上限随我方 HP 变化动态重算（暂在结界开启时计算一次）
- 天赋追击前目标被消灭则对新入场敌人发动（无敌人死亡模型）
- 终结技/天赋追击的削韧（show_stance_list 第二项语义待勘探）
- 普攻相邻目标的削韧（暂 0，待勘探）
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..buff import Buff, BuffDuration, StackRule
from ..damage import DamageType
from ..eidolon import get_rank_param, has_rank
from ..skill import SkillEffect, SkillType, get_skill_by_type
from . import register
from .base import CharacterModule, module_params

if TYPE_CHECKING:
    from ..simulator import ActionLog, BattleSimulator, CharacterUnit, EnemyState, PlayerAction
    from ..skill import Skill

# 技能 ID 常量（nanoka）
SKILL_NORMAL = "140301"
SKILL_SKILL = "140302"
SKILL_ULTRA = "140303"
SKILL_TALENT = "140304"
SKILL_TECHNIQUE = "140307"  # 秘技

ELEMENT = "Quantum"  # 量子属性

# 【神启】buff 标识
ORACLE_BUFF_ID = "tribbie_oracle_pen"
ORACLE_BUFF_NAME = "神启"
# A2 结界 HP 上限 buff 标识
A2_HP_BUFF_ID = "tribbie_a2_hp"
# A6 增伤 buff 标识
A6_BUFF_ID = "tribbie_a6_dmg"

# 行迹额外能力名称前缀（point_name 带省略号/标点，用前缀匹配）
TRACE_A2_NAME = "长翅膀的玻璃球"   # [0.09]
TRACE_A4_NAME = "岔路旁的小石子"   # [30, 1.5]
TRACE_A6_NAME = "城墙外的羊羔儿"   # [0.72, 3, 3]

# 行迹参数兜底常量（数据缺失时使用）
TRACE_A2_HP_RATIO = 0.09   # 结界期间 HP 上限 = 我方全体 HP 之和的 9%
TRACE_A4_START_ENERGY = 30.0  # 战斗开始回 30 能量
TRACE_A4_HIT_ENERGY = 1.5  # 我方其他目标攻击后回 1.5 能量
TRACE_A6_DMG = 0.72        # 天赋追击后增伤 72%/层
TRACE_A6_STACKS = 3        # 最多 3 层
TRACE_A6_TURNS = 3         # 持续 3 回合


@register
class TribbieModule(CharacterModule):
    """缇宝技能模块。"""

    CHAR_ID = "1403"

    # ── 状态（纯数据，deepcopy 安全）──────────────────────
    unit_id: str = ""              # 所属角色单位 ID（on_battle_start 时记录）
    field_turns: int = 0           # 结界剩余回合（缇宝回合开始 -1，0=已解除）
    vuln_contribution: float = 0.0  # 本模块对敌方 vulnerability 的贡献（增量式）
    # 天赋追击可用次数：{unit_id: bool}；缺省按 True（首次终结技可触发），
    # 缇宝施放终结技时清空（全部重置为可触发）
    ultra_ready: dict[str, bool] = {}
    # 已处理结界附加伤害的行动令牌集合（按行动计：一次攻击行动的多段命中
    # 只触发 1 次附加伤害；用集合避免连锁触发后令牌交替导致的去重失败）
    _extra_tokens: set[int] = set()
    # 已处理 A4 回能的行动令牌集合（同上，我方其他目标攻击按行动回能）
    _a4_tokens: set[int] = set()
    # 各行动被攻击的目标集合（延迟结算附加伤害用）：{action_token: [enemy_unit_id]}
    _action_targets: dict[int, list[str]] = {}
    # 各行动的日志（附加伤害并入对应行动的日志）：{action_token: ActionLog}
    _action_logs: dict[int, "ActionLog"] = {}
    # 各行动命中时的属性快照（附加伤害用命中时面板，避免吃到行动中段新增的 A6 等 buff）
    _action_stats: dict[int, "FinalStats"] = {}
    # 已经结算过附加伤害的行动令牌（追击链多段命中只触发一次；独立行动会提前结算）
    _flushed_tokens: set[int] = set()
    # 行迹参数（on_battle_start 从 skill_trees 读取）
    a2_hp_ratio: float = TRACE_A2_HP_RATIO
    a4_start_energy: float = TRACE_A4_START_ENERGY
    a4_hit_energy: float = TRACE_A4_HIT_ENERGY
    a6_dmg: float = TRACE_A6_DMG
    a6_max_stacks: int = TRACE_A6_STACKS
    a6_turns: int = TRACE_A6_TURNS

    # ── 星魂状态 ─────────────────────────────────────────
    eidolon_rank: int = 0
    e2_added_mult: float = 1.0          # E2：结界附加伤害倍率
    e2_extra_hits: int = 0              # E2：额外附加伤害次数
    e4_def_ignore: float = 0.0          # E4：神启期间我方全体无视防御
    e4_contribution: float = 0.0        # E4 对 enemy.def_reduce 的贡献
    e1_true_ratio: float = 0.0          # E1：附加伤害目标额外承受攻击总伤害比例的真实伤害
    e6_talent_trigger: bool = False     # E6：缇宝自身终结技后触发天赋追击
    e6_talent_dmg_bonus: float = 0.0    # E6：天赋追击追加到普通增伤乘区的数值

    # ── 头像徽章（交互页能量球）────────────────────────────
    # 战技【神启】剩余回合：紫色圆点（参考不死途追击充能徽章）
    BADGE_COLOR = "#B57DEE"
    oracle_limit: int = 3          # 神启总回合数（施放战技时按技能 #2 记录，供徽章显示）

    def orb_badge(self, sim: BattleSimulator) -> tuple[int, int] | None:
        """头像下方圆点徽章：战技【神启】剩余回合；未生效时返回 None。"""
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return None
        buff = next((b for b in char.buff_mgr.buffs if b.id == ORACLE_BUFF_ID), None)
        if buff is None or buff.duration_count <= 0:
            return None
        return (buff.duration_count, max(buff.duration_count, self.oracle_limit))

    # ── 事件钩子 ─────────────────────────────────────────

    def on_battle_start_setup(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        self.unit_id = char.unit_id
        self.field_turns = 0
        self.vuln_contribution = 0.0
        self.ultra_ready = {}
        self._extra_tokens = set()
        self._a4_tokens = set()
        self._action_targets = {}
        self._action_logs = {}
        self._action_stats = {}
        self._flushed_tokens = set()
        # 读取行迹额外能力参数
        self._read_trace_params(char)

        # 星魂参数
        self.eidolon_rank = max(0, min(6, int(getattr(char, "rank", 0))))
        if self.eidolon_rank >= 2 and has_rank(char.ranks_raw, 2):
            self.e2_added_mult = get_rank_param(char.ranks_raw, 2, 0, 1.2)
            self.e2_extra_hits = int(get_rank_param(char.ranks_raw, 2, 1, 1))
        else:
            self.e2_added_mult = 1.0
            self.e2_extra_hits = 0
        self.e4_def_ignore = (
            get_rank_param(char.ranks_raw, 4, 0, 0.18)
            if self.eidolon_rank >= 4 and has_rank(char.ranks_raw, 4) else 0.0
        )
        self.e4_contribution = 0.0
        self.e1_true_ratio = (
            get_rank_param(char.ranks_raw, 1, 0, 0.24)
            if self.eidolon_rank >= 1 and has_rank(char.ranks_raw, 1) else 0.0
        )
        self.e6_talent_trigger = self.eidolon_rank >= 6 and has_rank(char.ranks_raw, 6)
        self.e6_talent_dmg_bonus = (
            get_rank_param(char.ranks_raw, 6, 0, 7.29)
            if self.e6_talent_trigger else 0.0
        )
        # 【岔路旁的小石子】：战斗开始恢复 30 点能量（走能量恢复效率乘区）
        if self.a4_start_energy:
            sim.recover_energy(char, self.a4_start_energy)
        # 秘技进战：获得【神启】（140307 #1 回合）
        self._apply_oracle(
            sim, char,
            turns=int(module_params(char.skills.get(SKILL_TECHNIQUE), 1, 3)),
            ratio=module_params(char.skills.get(SKILL_SKILL), 1, 0.12),
        )
        self._sync_e4_def_ignore(sim, char)

    def on_turn_start(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """自身回合开始：结界剩余回合 -1，归零时解除结界。

        【神启】的回合扣减由 buff 系统处理（TURNS_SELF_START + source_unit=缇宝，
        只有缇宝回合开始时 tick）。
        """
        if char.unit_id != self.unit_id:
            return
        if self.field_turns <= 0:
            return
        self.field_turns -= 1
        if self.field_turns <= 0:
            self._close_field(sim, char)
        else:
            self._sync_a2_hp(sim, char)
        self._sync_e4_def_ignore(sim, char)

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
            # 普攻：主目标生命上限倍率伤害（#1；相邻目标 #2 在 on_skill_end 结算）
            if skill.effects:
                skill.effects[0].base_stat = "hp"
        elif skill_id == SKILL_SKILL:
            # 战技无伤害（#1 是抗性穿透而非倍率），清空误解析 effects
            skill.effects = []
            self._apply_oracle(
                sim, char,
                turns=int(module_params(skill, 2, 3)),
                ratio=module_params(skill, 1, 0.12),
            )
            self._sync_e4_def_ignore(sim, char)
        elif skill_id == SKILL_ULTRA:
            # 终结技：全体生命上限伤害（#1，多敌人）+ 开启结界（易伤影响本体伤害，
            # 故在伤害结算前 on_skill_cast 开启，本体伤害吃到易伤）。
            # 清空 effects，避免 _resolve_skill 单目标误结算；伤害延迟到 on_skill_end。
            skill.effects = []
            self._open_field(sim, char, skill)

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
        """结界附加伤害 + A4 行迹回能（均按行动计，一次行动只触发一次）。

        附加伤害延迟到行动结束结算（on_post_skill），以便从"本次行动被攻击
        的所有目标"中选取生命值最高者；附加伤害以 is_attack=False 打出
        （不进 on_attack_hit 分发），无递归问题。
        """
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return

        # 结界期间：记录被攻击目标（延迟到 on_post_skill 结算附加伤害）。
        # 附加伤害并入触发它的那次行动（log 为触发攻击的日志，不单独成行动）
        if self.field_turns > 0 and action_token not in self._flushed_tokens:
            self._action_targets.setdefault(action_token, []).append(target.unit_id)
            if action_token not in self._extra_tokens:
                self._extra_tokens.add(action_token)
                self._action_logs[action_token] = log
                # 快照命中时的面板：附加伤害按命中时属性计算（不吃行动中段新增的 buff）
                self._action_stats[action_token] = char.final_stats()

        # 【岔路旁的小石子】：我方其他目标攻击（按行动，缇宝自己不算）回能
        # 回能延迟到本次行动的动画链播完后发放（sim.defer_energy），
        # 与游戏内"攻击动画播完才回能"一致
        if attacker.unit_id != self.unit_id and action_token not in self._a4_tokens:
            self._a4_tokens.add(action_token)
            if self.a4_hit_energy:
                sim.defer_energy(char, self.a4_hit_energy, log=log)

    def on_skill_end(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """技能结算后：普攻相邻伤害 / 终结技全体伤害 / 队友终结技天赋追击。"""
        if self.field_turns > 0:
            owner = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
            if owner is not None:
                self._sync_a2_hp(sim, owner)
        if skill.skill_type == SkillType.NORMAL:
            self._normal_adjacent(sim, char, skill, target, log)
            return
        if skill.skill_type != SkillType.ULTRA:
            return
        if char.unit_id == self.unit_id:
            # 缇宝自身终结技：全体 #1 伤害（on_skill_cast 已清空 effects）
            self._ultra_aoe(sim, char, skill, log)
            # 缇宝施放终结技：重置我方其他角色可触发次数
            self.ultra_ready = {}
            # E6：缇宝施放终结技后，对敌方全体发动天赋追加攻击
            if self.e6_talent_trigger:
                self._ultra_follow_up(sim, char)
            return
        # 我方其他角色施放终结技后：缇宝发动天赋追加攻击（每角色最多 1 次）
        if self.ultra_ready.get(char.unit_id, True):
            self.ultra_ready[char.unit_id] = False
            self._ultra_follow_up(sim, char)

    def on_post_skill(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """技能（含追击链）完全结算后：结算附加伤害与 A2 生命上限。"""
        self._flush_added_damage(sim)
        if self.field_turns > 0:
            owner = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
            if owner is not None:
                self._sync_a2_hp(sim, owner)

    def on_extra_action_end(self, sim: BattleSimulator, char: CharacterUnit, log, token: int) -> None:
        """独立行动（追加攻击 / 忆灵技等）结算完毕：立即结算该行动的附加伤害。"""
        if self.field_turns <= 0:
            return
        self._flush_added_damage(sim, only_token=token)

    def _flush_added_damage(
        self, sim: BattleSimulator, only_token: int | None = None
    ) -> None:
        """结算待处理的结界附加伤害（取被攻击目标中生命值最高者）。

        Args:
            only_token: 只结算该行动令牌（独立行动结束时用）；None = 全部
        """
        if only_token is not None:
            pending = {
                t: v for t, v in self._action_targets.items() if t == only_token
            }
        else:
            pending = self._action_targets
        if not pending:
            return
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            self._action_targets.clear()
            self._action_logs.clear()
            self._action_stats.clear()
            return
        for token, unit_ids in list(pending.items()):
            # 同一行动只结算一次（追击链多段命中 / 独立行动的提前结算都靠它去重）
            if token in self._flushed_tokens:
                continue
            self._flushed_tokens.add(token)
            # 被攻击且仍在场的敌人（已死亡离场者不参与选取）
            targets = [e for e in sim.enemies if e.unit_id in unit_ids]
            if not targets:
                continue
            highest = max(targets, key=lambda e: e.current_hp)
            log = self._action_logs.get(token)
            # 快照“本次攻击总伤害”，E1 真实伤害只基于原攻击（不含附加伤害自身）
            action_damage = log.total_damage if log is not None else 0.0
            self._extra_damage(
                sim, char, highest,
                log,
                self._action_stats.get(token),
            )
            # E1：对附加伤害目标额外造成本次攻击总伤害 #1 的真实伤害
            if (
                self.e1_true_ratio > 0 and log is not None
                and action_damage > 0 and not highest.is_dead
            ):
                sim.deal_true_damage(
                    char, highest, action_damage * self.e1_true_ratio,
                    skill_type=SkillType.ADDED, log=log,
                )
        # 只清理本次结算的令牌（独立行动提前结算时不能清掉进行中主行动的记录）
        for token in list(pending):
            self._action_targets.pop(token, None)
            self._action_logs.pop(token, None)
            self._action_stats.pop(token, None)

    def enemy_buffs(
        self,
        sim: BattleSimulator,
        enemy: EnemyState,
    ) -> list[tuple[str, str]]:
        """结界 debuff：结界展开期间对所有敌人显示受伤提高。"""
        if self.field_turns <= 0 or self.vuln_contribution <= 0:
            return []
        desc = f"敌方目标受到的伤害提高 {self.vuln_contribution * 100:.1f}%"
        return [("结界", desc)]

    # ── 私有辅助 ─────────────────────────────────────────

    def _read_trace_params(self, char: CharacterUnit) -> None:
        """读取三个行迹额外能力参数（point_type=3，按名称前缀匹配）。"""
        for group in char.skill_trees_raw.values():
            if not isinstance(group, dict):
                continue
            for point in group.values():
                if not isinstance(point, dict) or point.get("point_type") != 3:
                    continue
                name = str(point.get("point_name", ""))
                params = point.get("param_list") or []
                if name.startswith(TRACE_A2_NAME) and params:
                    self.a2_hp_ratio = float(params[0])
                elif name.startswith(TRACE_A4_NAME) and len(params) >= 2:
                    self.a4_start_energy = float(params[0])
                    self.a4_hit_energy = float(params[1])
                elif name.startswith(TRACE_A6_NAME) and len(params) >= 3:
                    self.a6_dmg = float(params[0])
                    self.a6_max_stacks = int(params[1])
                    self.a6_turns = int(params[2])

    def _apply_oracle(self, sim: BattleSimulator, char: CharacterUnit, *, turns: int, ratio: float) -> None:
        """获得【神启】：我方全体目标全属性抗性穿透提高（自身回合开始 -1）。

        buff 加到全体我方角色（含缇宝自己），source_unit=缇宝：
        TURNS_SELF_START 的扣减按 source_unit 匹配，只有缇宝回合开始时才 tick。
        """
        if ratio <= 0 or turns <= 0:
            return
        self.oracle_limit = max(1, turns)
        for ally in sim.characters:
            ally.buff_mgr.add(Buff(
                id=ORACLE_BUFF_ID,
                name=ORACLE_BUFF_NAME,
                stat="res_pen",
                value=ratio,
                duration_type=BuffDuration.TURNS_SELF_START,
                duration_count=turns,
                source_unit=self.unit_id,
                stack_rule=StackRule.NO_STACK_SAME_NAME,
            ))

    def _open_field(self, sim: BattleSimulator, char: CharacterUnit, skill: Skill) -> None:
        """开启结界：敌方受伤提高 #2 + 持续 #4 回合 + A2 行迹生命上限。

        若已在结界中（刷新），先撤销旧贡献再按新参数重开。
        """
        # 敌方受伤提高（增量式，与千冶【煞火缠身】等其余模块的易伤共存；
        # 刷新结界时先归零旧贡献再应用新值）
        self._set_vulnerability(sim, 0.0)
        self._set_vulnerability(sim, module_params(skill, 2, 0.15))
        self.field_turns = int(module_params(skill, 4, 2))
        self._sync_a2_hp(sim, char)

    def _close_field(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """结界解除：撤销敌方易伤贡献、移除 A2 生命上限 buff。"""
        self._set_vulnerability(sim, 0.0)
        self.field_turns = 0
        char.buff_mgr.remove(A2_HP_BUFF_ID)

    def _sync_a2_hp(self, sim: BattleSimulator, owner: CharacterUnit) -> None:
        """A2 行迹【长翅膀的玻璃球】：动态重算结界期间的生命上限。

        数值 = 我方全体生命上限之和 × a2_hp_ratio。
        每次重算先移除旧 buff，避免自我叠加。
        """
        if self.field_turns <= 0:
            return
        owner.buff_mgr.remove(A2_HP_BUFF_ID)
        total_hp = sum(ally.final_stats().hp for ally in sim.characters)
        if self.a2_hp_ratio > 0 and total_hp > 0:
            owner.buff_mgr.add(Buff(
                id=A2_HP_BUFF_ID,
                name="长翅膀的玻璃球",
                stat="hp_flat",
                value=total_hp * self.a2_hp_ratio,
                duration_type=BuffDuration.PERMANENT,
                duration_count=-1,
                source_unit=owner.unit_id,
                stack_rule=StackRule.NO_STACK_SAME_NAME,
            ))

    def _set_vulnerability(self, sim: BattleSimulator, rate: float) -> None:
        """设置本模块对敌方易伤的贡献（增量式 diff 应用，与其他模块共存）。"""
        diff = rate - self.vuln_contribution
        self.vuln_contribution = rate
        for enemy in sim.enemies:
            enemy.vulnerability += diff

    def _oracle_active(self, char: CharacterUnit) -> bool:
        """缇宝当前是否处于【神启】状态。"""
        return any(buff.name == ORACLE_BUFF_NAME for buff in char.buff_mgr.buffs)

    def _sync_e4_def_ignore(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """E4：神启持续期间，我方全体造成伤害时无视目标 #1 防御。

        当前伤害公式把 def_ignore 与 def_reduce 加性合并，因此用
        enemy.def_reduce 的增量贡献实现，与其他模块减防共存。
        """
        rate = self.e4_def_ignore if self._oracle_active(char) else 0.0
        diff = rate - self.e4_contribution
        if abs(diff) < 1e-12:
            return
        self.e4_contribution = rate
        for enemy in sim.enemies:
            enemy.def_reduce += diff

    def _normal_adjacent(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """普攻「一百层的小火箭」#2 相邻目标伤害（主目标左右各一名）。

        按 enemy1..enemyN 排列，取主目标左右相邻敌人（2 名以上敌人时生效）；
        相邻伤害与主目标同属一次行动（用冻结令牌按行动去重）。
        """
        mult = module_params(skill, 2, 0.0)
        if mult <= 0 or target is None or not sim.enemies:
            return
        idx = next(
            (i for i, e in enumerate(sim.enemies) if e.unit_id == target.unit_id), None
        )
        if idx is None:
            return
        adjacent: list[EnemyState] = []
        if idx - 1 >= 0:
            adjacent.append(sim.enemies[idx - 1])
        if idx + 1 < len(sim.enemies):
            adjacent.append(sim.enemies[idx + 1])
        effect = SkillEffect(
            damage_type=DamageType.NORMAL,
            multiplier=mult,
            base_stat="hp",
            toughness_damage=0,  # TODO: 相邻目标削韧待勘探
            element=ELEMENT,
        )
        for enemy in adjacent:
            sim.deal_damage(
                char, enemy, effect,
                skill_type=SkillType.NORMAL, log=log,
                action_token=sim.frozen_action_token,
            )

    def _ultra_aoe(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        log: ActionLog,
    ) -> None:
        """终结技「猜猜这里住着谁」#1 全体生命上限量子伤害（每个敌人独立承受）。"""
        if not sim.enemies:
            return
        mult = module_params(skill, 1, 0.0)
        effect = SkillEffect(
            damage_type=DamageType.NORMAL,
            multiplier=mult,
            base_stat="hp",
            toughness_damage=self._skill_toughness(skill),
            element=ELEMENT,
        )
        for enemy in sim.enemies:
            sim.deal_damage(
                char, enemy, effect,
                skill_type=SkillType.ULTRA, log=log,
                action_token=sim.frozen_action_token,
            )

    def _skill_toughness(self, skill: Skill) -> float:
        """技能主削韧（show_stance_list[0]；缺失为 0）。"""
        stance = skill.raw.get("show_stance_list") or []
        if stance:
            return float(stance[0])
        return 0.0

    def _extra_damage(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        target: EnemyState,
        log: ActionLog | None,
        stats: "FinalStats | None" = None,
    ) -> None:
        """结界附加伤害：对目标造成 #3 生命上限量子附加伤害。

        - 攻击类型为【附加伤害】（SkillType.ADDED），不属于普攻/战技/
          终结技/追加攻击中的任何一种；伤害来源为缇宝。
        - 不单独成行动（不 begin_new_action）、不建独立日志——
          伤害直接并入触发它的那次行动（log 为触发攻击的日志）。
        - 不是"攻击"（is_attack=False）：不触发 on_attack_hit 钩子与
          NEXT_ATTACK buff tick，"攻击后"系效果（不死途天赋、千冶充能等）
          不受附加伤害影响；自身也不会递归触发。
        - target 由调用方选定（_flush_added_damage 取被攻击目标中生命最高者）。
        - stats 为命中时的属性快照（避免延迟结算吃到行动中段新增的 buff）。
        """
        ultra = char.skills.get(SKILL_ULTRA)
        mult = module_params(ultra, 3, 0.0) * self.e2_added_mult
        if mult <= 0:
            return
        effect = SkillEffect(
            damage_type=DamageType.NORMAL,
            multiplier=mult,
            base_stat="hp",
            toughness_damage=0,  # TODO: 附加伤害削韧待勘探
            element=ELEMENT,
        )
        hits = 1 + self.e2_extra_hits
        for _ in range(hits):
            sim.deal_damage(
                char, target, effect,
                skill_type=SkillType.ADDED, log=log, is_attack=False, stats=stats,
            )

    def _ultra_follow_up(self, sim: BattleSimulator, ult_char: CharacterUnit) -> None:
        """天赋【好忙好忙的缇宝】：其他角色施放终结技后，缇宝对敌方全体
        造成 #1 生命上限量子伤害（追加攻击，独立行动，追加攻击回能）。

        追击后叠加【城墙外的羊羔儿】增伤（A6 行迹）。
        注意：技能参数取自缇宝自己的 skills（ult_char 是施放终结技的队友）。
        """
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None or not sim.enemies:
            return
        talent = get_skill_by_type(char.skills, SkillType.TALENT)
        if talent is None:
            return
        mult = module_params(talent, 1, 0.0)
        if mult <= 0:
            return
        # 天赋追击是独立攻击行动（与触发它的终结技分开计数）
        sim.begin_new_action()
        target = sim.enemies[0]
        log = sim.make_follow_up_log(char, target, notes="天赋追击")
        # E6：天赋追加攻击伤害提高 729%，追加到普通增伤乘区。
        # 用本次追击专用 stats 快照实现，不修改角色 buff，避免把
        # 结界附加伤害等后续伤害也错误吃满该增伤。
        e6_stats = None
        if self.e6_talent_dmg_bonus > 0:
            e6_stats = char.final_stats()
            e6_stats.dmg_bonus += self.e6_talent_dmg_bonus
        # 对敌方全体造成伤害（遍历当前场上所有敌人）
        for enemy in sim.enemies:
            effect = SkillEffect(
                damage_type=DamageType.NORMAL,
                multiplier=mult,
                base_stat="hp",
                toughness_damage=0,  # TODO: 追击削韧待勘探（show_stance_list 第二项 15）
                element=ELEMENT,
            )
            sim.deal_damage(
                char, enemy, effect,
                skill_type=SkillType.FOLLOW_UP, log=log, stats=e6_stats,
            )
        # 追加攻击回能（天赋 sp_base=5）：暂存到本次行动动画播到一半时发放
        sim.defer_energy(char, talent.energy_recover, log=log)
        log.energy_after = char.energy
        log.sp_after = sim.sp.current
        # A6：施放天赋追击后，缇宝造成的伤害提高（最多 3 层，3 回合）
        self._stack_a6(sim, char)

    def _stack_a6(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """【城墙外的羊羔儿】：增伤 buff（STACK_LIMIT_N，满层刷新时效）。"""
        if self.a6_dmg <= 0:
            return
        char.buff_mgr.add(Buff(
            id=A6_BUFF_ID,
            name="城墙外的羊羔儿",
            stat="dmg_bonus",
            value=self.a6_dmg,
            duration_type=BuffDuration.TURNS_SELF_START,
            duration_count=self.a6_turns,
            source_unit=char.unit_id,
            stack_rule=StackRule.STACK_LIMIT_N,
            max_stacks=self.a6_max_stacks,
        ))
