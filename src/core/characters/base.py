"""角色技能模块基类。

每个真实角色一个模块，通过事件钩子接入模拟器（模拟器发事件、模块响应）。
对比模拟器中硬编码的欢愉/阿哈机制，模块化让新角色无需改动模拟器核心。

约定：
- 子类定义 CHAR_ID（nanoka 角色 ID）与状态字段（纯数据：str/int/float/list），
  不持有 sim/char 引用——事件钩子每次传入，保证 snapshot() deepcopy 安全。
- 钩子按需覆盖，未覆盖的钩子走基类空实现（模拟器 getattr 分发，缺失即跳过）。
- 技能参数经 skill.params 读取（#N → params[N-1]），数据缺失时钩子应 no-op
  并在日志 notes 中标注，保证预设角色（无真实数据）不崩溃。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..simulator import BattleSimulator, CharacterUnit, EnemyState, PlayerAction
    from ..skill import Skill, SkillEffect, SkillType
    from ..simulator import ActionLog


class CharacterModule:
    """角色技能模块基类。"""

    CHAR_ID: str = ""  # nanoka 角色 ID（如 "1504"）

    # ── 事件钩子（按需覆盖）──────────────────────────────

    def on_battle_start_setup(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """战斗开始·第一阶段：全队光环/常驻 buff/治疗/能量等，先于进战伤害生效。"""

    def on_battle_start(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """战斗开始·第二阶段：进战动作（如秘技伤害）。"""

    def on_turn_start(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """角色回合开始（预留）。"""

    def on_turn_end(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """角色回合结束（预留）。"""

    def on_skill_cast(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """技能释放时（伤害结算前）：标记目标、追加伤害/回 SP 等。"""

    def on_resolve_skill(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill_type,
        skill: Skill,
    ) -> Any:
        """技能解析钩子（回合行动与终结技插队共用）：替换或拒绝技能。

        返回约定：
        - 原 skill 对象 → 不参与（继续下一个模块）
        - 新 Skill → 替换（如千冶无量忿怒下普攻/终结技切换为强化版）
        - None → 拒绝施放（回合照常消耗、无结算，如千冶无法施放战技）

        注意：返回的新 Skill 会直接用于伤害结算，其 effects 的 base_stat
        等字段需由模块保证正确（可在 on_skill_cast 中修正）。
        """
        return skill  # 默认不参与

    def damage_secondary_type(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill_type: SkillType,
    ) -> SkillType | None:
        """本次施放的技能，其**所有主伤害段**额外视为哪种技能类型（默认 None）。

        调用时机：`_resolve_skill` 结算主伤害段之前，**每个角色模块**都会收到
        分发（`char` 是本次施放技能的角色，不一定是本模块所属角色——如千冶 E2
        的「我方角色施放终结技造成伤害时视为追加攻击」对全队生效）。

        返回值约定：
        - None → 不参与（默认）
        - SkillType → 本次主伤害段额外标注该类型：写入
          `DamageRecord.secondary_skill_type`，并据此计入对应增伤乘区
          （如 FOLLOW_UP → `follow_up_dmg_bonus` / `follow_up_crit_dmg_bonus`）

        多个模块都返回非 None 时，按模块注册顺序（= 队伍顺序）取**第一个**。
        """
        return None

    def on_countdown(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        log: ActionLog,
    ) -> None:
        """行动条倒计时行动（如千冶无量忿怒倒计时）：结界解除等。"""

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
        """攻击命中后（削韧/击破结算后）：判定天赋追加攻击等。

        skill 为发起攻击的技能；模块通过 deal_damage 发起的攻击时为 None。
        action_token: 本次命中的稳定行动令牌（模块按"行动"粒度去重用；
        分发循环内 begin_new_action 不会影响本命中的令牌值）。
        """

    def on_skill_end(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """技能结算后（本行动日志已入列）：触发终结技强化链等。"""

    def on_post_skill(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """技能结算（含所有模块 on_skill_end、追击链）完成后：做收尾结算。

        在所有模块 on_skill_end 之后分发，顺序无关——供需要"行动完全结束"
        才结算的效果使用（如缇宝结界附加伤害取被攻击目标中生命值最高者）。
        """

    def on_extra_action_end(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        log: ActionLog | None,
        token: int,
    ) -> None:
        """一次"独立行动"（追加攻击 / 忆灵技 / 秘技进战等）结算完毕。

        这类行动不经过 `_resolve_skill`，因此没有 `on_post_skill`；需要
        "攻击后触发"的收尾效果（如缇宝结界附加伤害）在这里结算。
        """

    def on_enemy_act(
        self,
        sim: BattleSimulator,
        enemy: EnemyState,
        log: ActionLog,
    ) -> None:
        """怪物行动后：敌方回合计时（如千冶【煞火缠身】剩余回合 -1）。"""

    def on_enemy_dead(
        self,
        sim: BattleSimulator,
        enemy: EnemyState,
    ) -> None:
        """敌人死亡离场后：清理模块对它的引用（如饲饵、煞火缠身）。"""

    def on_incoming_damage(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        amount: float,
        source: Any,
        context: Any = None,
    ) -> float:
        """我方角色即将受到伤害：返回减免后的最终伤害。

        返回非数值（None）表示不参与减免，按原伤害结算。
        """
        return amount

    def on_damage_taken(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        amount: float,
        source: Any,
        context: Any = None,
    ) -> None:
        """我方角色受到伤害（敌方攻击等外部来源）。

        当前为“我方受击模型”的最小实现：敌方攻击结算后触发，
        供星魂等效果使用（如千冶 E6）。默认不处理。
        """

    def enemy_buffs(
        self,
        sim: BattleSimulator,
        enemy: EnemyState,
    ) -> list[tuple[str, str]]:
        """返回本模块施加在该敌人身上的 debuff（名称, 描述）列表；无则返回空列表。

        供 UI 敌方目标 buff 弹窗逐条展示（不合并数值）。
        """
        return []

    def skill_deny_reason(self, sim: BattleSimulator, char: CharacterUnit) -> str | None:
        """战技施放被拒绝的原因（None=可施放）。UI 弹窗提示用。"""
        return None

    def heal_bonus_extra(self, sim: BattleSimulator) -> float:
        """面板「治疗量加成」的额外值（0 = 无）。UI 查询用。

        这些加成**不进** `final_stats().outgoing_heal`，而是在治疗结算时以
        `sim.heal(..., extra_heal_bonus=)` **同乘区加算**（如风堇【暴风停歇】
        按超速点数提高治疗量）。UI 把本值与 `outgoing_heal` 相加后展示。
        """
        return 0.0


def module_params(skill: Any, index: int, default: float) -> float:
    """读取技能参数 #N（params[N-1]），缺失或越界时返回默认值。

    Args:
        skill: Skill 对象（无真实数据时 params 为空）
        index: 参数序号（#1 → index=1）
        default: 缺失时的回退值
    """
    params = getattr(skill, "params", None) or []
    if 1 <= index <= len(params):
        return params[index - 1]
    return default
