"""不死途（Ashveil）技能模块。char_id=1504，巡猎 / 雷 / 5 星。

机制：
- 【饲饵】：敌方单体标记，仅最新目标生效（施加新饲饵时旧饲饵失效）。
  场上存在饲饵时，敌方全体防御力降低（战技 #4）。
- 【充能】：初始 #1（2）点、上限 #2（3）点；终结技获得 #2（3）点；
  天赋追加攻击消耗 #3（1）点。
- 【婪酣】：上限 #6（12）层；天赋追加攻击获得 #5（2）层；
  终结技强化追加攻击每消耗 #3（4）层额外造成 1 段伤害。
- 天赋追加攻击：饲饵受到我方其他目标攻击后触发——
  回能量 #7（8）、消耗 1 点充能对饲饵追加攻击（#4 倍率）、获得 2 层婪酣。

技能（nanoka ID，参数经 skill.params 读取，#N → params[N-1]）：
- 150401 普攻「利爪，授以礼仪」
- 150402 战技「鞭哨，逐尽恶兽」：#1 首段倍率（1→2）、#3 额外段倍率（0.5→1）、
  #4 敌方全体减防（0.2→0.4）、#5 额外段命中时回战技点（1）
- 150403 终结技「飨宴，自始无终」：#1 首段倍率（2→4）、#2 获得充能（3）、
  #3 婪酣消耗层数（4）、#4 强化追击/额外段倍率（1→2）
- 150404 天赋「宿怨，切齿奉还」：#1 初始充能（2）、#2 充能上限（3）、
  #3 追击消耗充能（1）、#4 追击倍率（1→2）、#5 获得婪酣（2）、
  #6 婪酣上限（12）、#7 回能量（8）
- 150407 秘技：战前机制，不建模

已实现：
- 一次追击分为 10 段伤害；10 段合计削韧 5（每段 0.5）。
- 终结技强化追击/婪酣追击的致命攻击转移：击杀饲饵后继续攻击新饲饵。
- 额外能力【罪途】【影肢】【头狼】（point_type=3，按 point_name 读取）：
  - 影肢：追加攻击造成的伤害提高 #1（80%），每有 1 层婪酣额外提高 #3（10%）
    —— 以 `follow_up_dmg_bonus` buff 挂载，随婪酣层数实时同步。
  - 头狼：我方全体暴击伤害提高 #1（40%），我方追加攻击暴击伤害额外提高 #2（80%）。

未建模（TODO）：
- 暂无其他追加攻击削韧明细。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..buff import Buff, BuffDuration, StackRule
from ..damage import DamageType
from ..eidolon import get_rank_param
from ..skill import SkillEffect, SkillType, get_skill_by_type
from . import register
from .base import CharacterModule, module_params

if TYPE_CHECKING:
    from ..simulator import ActionLog, BattleSimulator, CharacterUnit, EnemyState, PlayerAction
    from ..skill import Skill

# 技能 ID 常量（nanoka）
SKILL_NORMAL = "150401"
SKILL_SKILL = "150402"
SKILL_ULTRA = "150403"
SKILL_TALENT = "150404"
SKILL_TECHNIQUE = "150407"  # 秘技（注意：150406 迷宫普攻同为 Technique 类型但无参数）

ELEMENT = "Thunder"  # 雷属性

# 影肢：追加攻击增伤 buff（stat=follow_up_dmg_bonus，随婪酣层数同步）
SHADOW_LIMB_BUFF_ID = "ashveil_shadow_limb"


@register
class AshveilModule(CharacterModule):
    """不死途技能模块。"""

    CHAR_ID = "1504"

    # 充能指示样式（UI 头像徽章）：圆点模式（紫色实心/空心圆点）
    CHARGE_STYLE = "dots"
    CHARGE_MAX = 3  # 追击充能上限（天赋 #2）

    # ── 状态（纯数据，deepcopy 安全）──────────────────────
    unit_id: str = ""        # 所属角色单位 ID（on_battle_start 时记录）
    bait_unit_id: str = ""   # 当前饲饵（仅最新目标生效）
    charge: float = 2        # 充能（战斗开始时按天赋 #1 重置）
    greed: int = 0           # 婪酣层数
    # 本模块对敌方 def_reduce 的贡献值（增量式累加/撤销，
    # 与千冶【煞火缠身】等其余模块的减防贡献共存）
    def_reduce_contribution: float = 0.0
    # ── 星魂状态 ─────────────────────────────────────────
    eidolon_rank: int = 0
    greed_cap: int = 12               # 婪酣上限（E2 提高到 18）
    e2_return_rate: float = 0.0       # E2：强化追击后返还已移除婪酣的比例
    e4_atk_buff: float = 0.0          # E4：终结技后攻击力提高
    e4_atk_turns: int = 0
    e1_vuln: float = 0.0             # E1：普通易伤
    e1_low_vuln: float = 0.0         # E1：低血量易伤
    e1_hp_ratio: float = 0.5         # E1：低血量阈值
    _e1_vuln_contrib: dict[str, float] = {}
    e6_res_reduce: float = 0.0       # E6：饲饵存在时敌方全抗性降低
    _e6_res_original: dict[str, dict[str, float]] = {}
    e6_dmg_per_greed: float = 0.0    # E6：每层婪酣增伤
    e6_max_stacks: int = 30
    greed_gained_total: int = 0      # E6：整场战斗累计获得过的婪酣层数
    trace_headwolf_crit: float = 0.0        # 头狼：我方全体暴击伤害提高
    trace_headwolf_follow_crit: float = 0.0 # 头狼：我方追加攻击暴击伤害额外提高
    trace_shadow_base: float = 0.0          # 影肢：追加攻击伤害提高
    trace_shadow_per_greed: float = 0.0     # 影肢：每层婪酣追加攻击额外提高

    # 已处理天赋的受击行动令牌集合（按行动计：一次攻击行动的多段命中
    # 只触发一次"固定回 8 能量 + 追击判定"，避免战技 5 段回 5 次）。
    # 用集合而非单值：连锁触发（追击/追加战技 begin_new_action）后令牌
    # 交替（T/T+1/T+2），单值无法去重"较早令牌"的后续命中（同千冶）。
    _proc_tokens: set[int] = set()

    # ── 事件钩子 ─────────────────────────────────────────

    def on_battle_start_setup(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        self.unit_id = char.unit_id
        talent = get_skill_by_type(char.skills, SkillType.TALENT)
        self.charge = module_params(talent, 1, 2)  # 初始充能 #1
        self.bait_unit_id = ""
        self.greed = 0
        self._proc_tokens = set()

        # 星魂参数
        self.eidolon_rank = max(0, min(6, int(getattr(char, "rank", 0))))
        self.greed_cap = (
            int(get_rank_param(char.ranks_raw, 2, 0, 18))
            if self.eidolon_rank >= 2
            else int(module_params(talent, 6, 12))
        )
        self.e2_return_rate = (
            get_rank_param(char.ranks_raw, 2, 1, 0.35)
            if self.eidolon_rank >= 2 else 0.0
        )
        self.e4_atk_buff = (
            get_rank_param(char.ranks_raw, 4, 0, 0.40)
            if self.eidolon_rank >= 4 else 0.0
        )
        self.e4_atk_turns = (
            int(get_rank_param(char.ranks_raw, 4, 1, 3))
            if self.eidolon_rank >= 4 else 0
        )
        if self.eidolon_rank >= 1:
            self.e1_vuln = get_rank_param(char.ranks_raw, 1, 0, 0.24)
            self.e1_low_vuln = get_rank_param(char.ranks_raw, 1, 2, 0.36)
            self.e1_hp_ratio = get_rank_param(char.ranks_raw, 1, 1, 0.50)
        else:
            self.e1_vuln = self.e1_low_vuln = 0.0
            self.e1_hp_ratio = 0.50
        if self.eidolon_rank >= 6:
            self.e6_res_reduce = get_rank_param(char.ranks_raw, 6, 0, 0.20)
            self.e6_dmg_per_greed = get_rank_param(char.ranks_raw, 6, 1, 0.04)
            self.e6_max_stacks = int(get_rank_param(char.ranks_raw, 6, 2, 30))
        else:
            self.e6_res_reduce = 0.0
            self.e6_dmg_per_greed = 0.0
            self.e6_max_stacks = 30
        self._e1_vuln_contrib = {}
        self._e6_res_original = {}
        self.greed_gained_total = 0
        self._read_headwolf_trace(sim, char)
        self._read_shadow_limb_trace(char)
        # 影肢：追加攻击增伤随婪酣层数（初始 0 层）
        self._sync_shadow_limb(char)
        # 战斗开始：当前场上生命值最低的敌方单体成为饲饵
        lowest = self._lowest_hp_enemy(sim)
        if lowest is not None:
            self._set_bait(sim, char, lowest)
        # 星魂常驻效果先挂载，确保秘技进战伤害能吃到 E1/E6
        self._sync_e1_vulnerability(sim)
        self._sync_e6_res(sim)
        self._update_e6_dmg_buff(char)

    def on_battle_start(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """进战动作：秘技伤害与秘技充能。"""
        self._technique_on_battle_start(sim, char)

    def on_skill_cast(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        if target is None:
            return
        skill_id = str(skill.id)

        if skill_id == SKILL_SKILL:
            self._on_skill(sim, char, target, log)
        elif skill_id == SKILL_ULTRA:
            # 终结技：先标记饲饵（首段伤害即可享受减防）
            self._set_bait(sim, char, target)
            self._apply_e4_atk_buff(sim, char)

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
        """天赋：饲饵被我方其他目标攻击后触发追加攻击。

        按行动计（一次攻击行动的多段命中只触发一次天赋效果），
        用分发时冻结的 action_token 去重（同千冶，避免分发循环内
        begin_new_action 修改全局令牌导致的误判）。
        """
        if not self.bait_unit_id or target.unit_id != self.bait_unit_id:
            return
        # 防自激：不死途自己的攻击不触发（含其追加攻击自身，避免链式递归）
        if attacker.unit_id == self.unit_id:
            return
        # 行动级去重：战技 5 段命中只算一次"受到攻击"（用集合，乱序令牌也能正确去重）
        if action_token in self._proc_tokens:
            return
        self._proc_tokens.add(action_token)
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return
        self._sync_e1_vulnerability(sim)
        # 固定回能跟着"被攻击"这次攻击的动画到账（log 即触发攻击的日志）
        self._talent_follow_up(sim, char, log)

    def on_skill_end(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        target: EnemyState | None,
        log: ActionLog,
    ) -> None:
        """终结技：获得充能 + 强化天赋追加攻击链。"""
        if str(skill.id) != SKILL_ULTRA or target is None:
            return
        ultra = skill
        talent = get_skill_by_type(char.skills, SkillType.TALENT)

        # 获得充能（钳制到上限）
        charge_max = module_params(talent, 2, 3)
        self.charge = min(self.charge + module_params(ultra, 2, 3), charge_max)

        # 终结技后的追击链视为一次独立攻击行动（开启新行动令牌）：
        # 终结技本体命中算 1 次攻击，强化追击 + 婪酣追击整体算 1 次攻击
        sim.begin_new_action()

        # 强化天赋追加攻击（不消耗充能），倍率 = 终结技 #4
        # 基础的一次强化追击有追加攻击回能（天赋 sp_base=5）
        mult = module_params(ultra, 4, 1.0)
        follow_up_recover = talent.energy_recover
        self._follow_up_attack(
            sim, char, target, mult,
            notes="强化追击", energy_recover=follow_up_recover,
            transfer_on_kill=True,
        )

        # 每消耗 #3 层婪酣额外 1 段（#4 倍率）
        # 婪酣额外攻击不提供追加攻击回能（用户实测校准）
        # 致命攻击转移：目标被击杀后，剩余追击继续攻击新饲饵。
        greed_cost = int(module_params(ultra, 3, 4))
        greed_before = self.greed
        while self.greed >= greed_cost:
            self.greed -= greed_cost
            # 婪酣减少：影肢的追加攻击增伤同步下调（本次追击按消耗后的层数结算）
            self._sync_shadow_limb(char)
            current_target = self._bait(sim) or target
            if current_target is None:
                break
            self._follow_up_attack(
                sim, char, current_target, mult,
                notes="婪酣追击", energy_recover=0,
                transfer_on_kill=True,
            )
        # E2：强化天赋追加攻击后，返还本次移除婪酣层数的 #2
        removed = greed_before - self.greed
        if self.e2_return_rate > 0 and removed > 0:
            refund = int(removed * self.e2_return_rate)
            self.greed = min(self.greed_cap, self.greed + refund)
            self.greed_gained_total += refund
            self._sync_shadow_limb(char)
            self._update_e6_dmg_buff(char)

    def on_enemy_dead(self, sim: BattleSimulator, enemy: EnemyState) -> None:
        """饲饵死亡：转移到当前生命值最低的存活敌人（无存活则清除饲饵与减防）。"""
        if enemy.unit_id != self.bait_unit_id:
            return
        char = next((c for c in sim.characters if c.unit_id == self.unit_id), None)
        if char is None:
            return
        self.bait_unit_id = ""
        lowest = self._lowest_hp_enemy(sim)
        if lowest is not None:
            self._set_bait(sim, char, lowest)
        else:
            self._update_def_reduce(sim, char)
            self._sync_e6_res(sim)

    def enemy_buffs(
        self,
        sim: BattleSimulator,
        enemy: EnemyState,
    ) -> list[tuple[str, str]]:
        """饲饵 debuff：减防对所有敌人生效，饲饵标记仅当前饲饵目标显示。"""
        items: list[tuple[str, str]] = []
        # 场上存在饲饵时，敌方全体减防（对所有敌人生效）
        if self.bait_unit_id and self.def_reduce_contribution:
            items.append((
                "饲饵·防御降低",
                f"敌方全体防御降低 {self.def_reduce_contribution * 100:.1f}%",
            ))
        # 仅当前饲饵目标显示标记
        if enemy.unit_id == self.bait_unit_id:
            items.append(("饲饵", "当前为不死途的饲饵目标"))
        # E1：不死途在场时，敌方全体受伤提高（低血量时提高更多）
        if self.e1_vuln > 0:
            rate = self._e1_vuln_for(enemy)
            items.append(("小心，满月不可外出", f"受到伤害提高 {rate * 100:.1f}%"))
        # E6：饲饵存在时，敌方全属性抗性降低
        if self.bait_unit_id and self.e6_res_reduce > 0:
            items.append(("结局，或许无人生还", f"全属性抗性降低 {self.e6_res_reduce * 100:.1f}%"))
        return items

    # ── 私有辅助 ─────────────────────────────────────────

    def _technique_on_battle_start(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """秘技（150407）进战效果：对敌方全体造成攻击力 #2 倍率雷伤，获得 #3 点充能。

        按技能 ID 精确查找：真实数据中 150406（迷宫普攻）同为 Technique 类型
        但 params 为空，get_skill_by_type 会误取到它。
        """
        technique = char.skills.get(SKILL_TECHNIQUE)
        if technique is None:
            return
        params = technique.params
        if len(params) < 3:
            return
        multiplier = params[1]   # #2 伤害倍率（100%）
        charge_gain = int(params[2])  # #3 获得充能

        # 获得充能（钳制到天赋上限）
        talent = get_skill_by_type(char.skills, SkillType.TALENT)
        charge_max = module_params(talent, 2, 3)
        self.charge = min(self.charge + charge_gain, charge_max)

        # 对敌方全体造成伤害（技能类型=秘技）
        for enemy in sim.enemies:
            log = sim.make_follow_up_log(char, enemy, notes="秘技进战", action_type="technique")
            effect = SkillEffect(
                damage_type=DamageType.NORMAL,
                multiplier=multiplier,
                toughness_damage=0,
                element=ELEMENT,
            )
            sim.deal_damage(char, enemy, effect, skill_type=SkillType.TECHNIQUE, log=log)
            log.energy_after = char.energy

    def _on_skill(self, sim: BattleSimulator, char: CharacterUnit, target: EnemyState, log: ActionLog) -> None:
        """战技处理：饲饵标记 / 额外伤害 / 回 SP / 减防。"""
        skill = get_skill_by_type(char.skills, SkillType.SKILL)
        if skill is None:
            return

        if self.bait_unit_id == target.unit_id:
            # 目标已是饲饵：额外伤害 + 恢复战技点
            extra_mult = module_params(skill, 3, 0.0)
            if extra_mult:
                effect = SkillEffect(
                    damage_type=DamageType.NORMAL,
                    multiplier=extra_mult,
                    toughness_damage=0,
                    element=ELEMENT,
                )
                sim.deal_damage(char, target, effect, skill_type=SkillType.SKILL, log=log)
            sp_refund = int(module_params(skill, 5, 0))
            if sp_refund:
                sim.sp.recover(sp_refund)
                log.sp_after = sim.sp.current
        elif not self.bait_unit_id:
            # 场上无饲饵：立即使当前场上生命值最低的敌方单体成为饲饵
            lowest = self._lowest_hp_enemy(sim)
            if lowest is not None:
                self._set_bait(sim, char, lowest)
        # 已有饲饵且目标不同：战技仍使目标成为新饲饵（仅最新目标生效）
        else:
            self._set_bait(sim, char, target)

    def _set_bait(self, sim: BattleSimulator, char: CharacterUnit, target: EnemyState) -> None:
        """置饲饵（仅最新目标生效）并更新减防。"""
        self.bait_unit_id = target.unit_id
        self._update_def_reduce(sim, char)
        self._sync_e6_res(sim)

    def _update_def_reduce(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """场上存在饲饵 → 敌方全体减防 = 战技 #4；否则撤销本模块贡献。

        增量式：只应用本模块贡献值的变化（diff），
        与其他模块的减防（如千冶【煞火缠身】）共存。
        """
        rate = 0.0
        if self.bait_unit_id:
            skill = get_skill_by_type(char.skills, SkillType.SKILL)
            rate = module_params(skill, 4, 0.0)
        diff = rate - self.def_reduce_contribution
        self.def_reduce_contribution = rate
        for enemy in sim.enemies:
            enemy.def_reduce += diff

    def _talent_follow_up(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        trigger_log: ActionLog | None = None,
    ) -> None:
        """天赋（受到攻击后）：固定回能 → 充能足够时追击（独立行动）。

        由 on_attack_hit 按行动去重后调用（战技 5 段命中只触发一次）。
        固定回能 #7 与充能无关（充能不足时追击不触发，回能照常）。

        Args:
            trigger_log: 触发天赋的那次攻击日志——固定回能归属于它（即跟着
                触发攻击的动画段到账，而不是等自己的追击动画）
        """
        talent = get_skill_by_type(char.skills, SkillType.TALENT)
        if talent is None:
            return
        # 固定回能量（#7，8 点）：描述带"固定"字样，不受能量恢复效率影响；
        # 延迟到触发它的那次攻击动画开始时回能（sim.defer_energy）
        talent_energy = module_params(talent, 7, 0)
        # 充能不足则不追击（回能照常；追击是"额外施放"）
        charge_cost = module_params(talent, 3, 1)
        if self.charge < charge_cost:
            sim.defer_energy(char, talent_energy, fixed=True, log=trigger_log)
            return
        self.charge -= charge_cost
        # 天赋追击是独立攻击行动（与触发它的那次攻击分开计数）
        sim.begin_new_action()
        # 追击伤害（#4 倍率）；天赋追加攻击有追加攻击回能（天赋 sp_base=5）
        mult = module_params(talent, 4, 0.0)
        if mult:
            self._follow_up_attack(
                sim, char, self._bait(sim), mult,
                notes="天赋追击", energy_recover=talent.energy_recover,
            )
        # 天赋固定回能归属于"被攻击"那次攻击：挂在触发攻击的日志上
        sim.defer_energy(char, talent_energy, fixed=True, log=trigger_log)
        # 获得婪酣（钳制上限；E2 提高上限）
        # 注意：婪酣在追击伤害结算之后才获得（天赋描述"造成伤害，随后获得婪酣"），
        # 因此本次追击的影肢增伤仍按获得前的层数结算。
        greed_before = self.greed
        greed_gain = int(module_params(talent, 5, 2))
        self.greed = min(greed_before + greed_gain, self.greed_cap)
        self.greed_gained_total += self.greed - greed_before
        self._sync_shadow_limb(char)
        self._update_e6_dmg_buff(char)

    def _read_shadow_limb_trace(self, char: CharacterUnit) -> None:
        """影肢：不死途追加攻击伤害提高 #1（80%），每层婪酣额外提高 #3（10%）。"""
        self.trace_shadow_base = 0.0
        self.trace_shadow_per_greed = 0.0
        for group in char.skill_trees_raw.values():
            if not isinstance(group, dict):
                continue
            for point in group.values():
                if not isinstance(point, dict) or point.get("point_type") != 3:
                    continue
                if point.get("point_name") != "影肢":
                    continue
                params = point.get("param_list") or []
                if len(params) >= 1:
                    self.trace_shadow_base = float(params[0])
                if len(params) >= 3:
                    self.trace_shadow_per_greed = float(params[2])
                return

    def _sync_shadow_limb(self, char: CharacterUnit) -> None:
        """把「影肢」的追加攻击增伤同步为当前婪酣层数对应的值。

        以 buff（`stat="follow_up_dmg_bonus"`）挂载：追加攻击结算时
        `_calc_skill_damage` 会把它计入增伤区（仅 `skill_type == FOLLOW_UP`）。
        婪酣减少（终结技消耗）时要同步下调，因此直接改已有 buff 的 value，
        不能走 `BuffManager.add()` 的"取较大值"逻辑。
        """
        if self.trace_shadow_base <= 0 and self.trace_shadow_per_greed <= 0:
            return
        value = self.trace_shadow_base + self.trace_shadow_per_greed * self.greed
        for buff in char.buff_mgr.buffs:
            if buff.id == SHADOW_LIMB_BUFF_ID:
                buff.value = value
                return
        char.buff_mgr.add(Buff(
            id=SHADOW_LIMB_BUFF_ID,
            name="影肢",
            stat="follow_up_dmg_bonus",
            value=value,
            duration_type=BuffDuration.PERMANENT,
            duration_count=-1,
            source_unit=char.unit_id,
            stack_rule=StackRule.NO_STACK_SAME_NAME,
        ))

    def _read_headwolf_trace(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """头狼：我方全体暴击伤害提高；我方追加攻击暴击伤害额外提高。"""
        self.trace_headwolf_crit = 0.0
        self.trace_headwolf_follow_crit = 0.0
        for group in char.skill_trees_raw.values():
            if not isinstance(group, dict):
                continue
            for point in group.values():
                if not isinstance(point, dict) or point.get("point_type") != 3:
                    continue
                if point.get("point_name") != "头狼":
                    continue
                params = point.get("param_list") or []
                if len(params) >= 1:
                    self.trace_headwolf_crit = float(params[0])
                if len(params) >= 2:
                    self.trace_headwolf_follow_crit = float(params[1])
                break
        if self.trace_headwolf_crit <= 0:
            return
        for ally in sim.characters:
            ally.buff_mgr.add(Buff(
                id="ashveil_headwolf_crit",
                name="头狼·暴击伤害",
                stat="crit_dmg",
                value=self.trace_headwolf_crit,
                duration_type=BuffDuration.PERMANENT,
                duration_count=-1,
                source_unit=char.unit_id,
                stack_rule=StackRule.NO_STACK_SAME_NAME,
            ))
            if self.trace_headwolf_follow_crit > 0:
                ally.buff_mgr.add(Buff(
                    id="ashveil_headwolf_follow_crit",
                    name="头狼·追加暴伤",
                    stat="follow_up_crit_dmg_bonus",
                    value=self.trace_headwolf_follow_crit,
                    duration_type=BuffDuration.PERMANENT,
                    duration_count=-1,
                    source_unit=char.unit_id,
                    stack_rule=StackRule.NO_STACK_SAME_NAME,
                ))

    def _e1_vuln_for(self, enemy: EnemyState) -> float:
        """E1：目标当前生命值百分比 ≤ 阈值时使用更高易伤。"""
        if enemy.max_hp > 0 and enemy.current_hp / enemy.max_hp <= self.e1_hp_ratio:
            return self.e1_low_vuln
        return self.e1_vuln

    def _sync_e1_vulnerability(self, sim: BattleSimulator) -> None:
        """E1：不死途在场时，敌方全体受到伤害提高（增量式，与其他易伤共存）。"""
        if self.e1_vuln <= 0:
            if not self._e1_vuln_contrib:
                return
            for enemy in sim.enemies:
                old = self._e1_vuln_contrib.get(enemy.unit_id, 0.0)
                enemy.vulnerability -= old
            self._e1_vuln_contrib = {}
            return
        for enemy in sim.enemies:
            old = self._e1_vuln_contrib.get(enemy.unit_id, 0.0)
            rate = self._e1_vuln_for(enemy)
            enemy.vulnerability += rate - old
            self._e1_vuln_contrib[enemy.unit_id] = rate

    def _sync_e6_res(self, sim: BattleSimulator) -> None:
        """E6：场上存在饲饵时降低敌方全体全属性抗性；无饲饵时恢复。"""
        active = bool(self.bait_unit_id) and self.e6_res_reduce > 0
        if active and not self._e6_res_original:
            for enemy in sim.enemies:
                self._e6_res_original[enemy.unit_id] = dict(enemy.resistance)
                enemy.resistance = {
                    element: value - self.e6_res_reduce
                    for element, value in enemy.resistance.items()
                }
        elif not active and self._e6_res_original:
            for enemy in sim.enemies:
                original = self._e6_res_original.get(enemy.unit_id)
                if original is not None:
                    enemy.resistance = dict(original)
            self._e6_res_original = {}

    def _update_e6_dmg_buff(self, char: CharacterUnit) -> None:
        """E6：整场累计获得过的婪酣层数 → 常驻普通增伤 buff（最多 30 层）。"""
        buff_id = "ashveil_e6_greed_dmg"
        char.buff_mgr.remove(buff_id)
        if self.e6_dmg_per_greed <= 0 or self.greed_gained_total <= 0:
            return
        stacks = min(self.greed_gained_total, self.e6_max_stacks)
        char.buff_mgr.add(Buff(
            id=buff_id,
            name="结局，或许无人生还",
            stat="dmg_bonus",
            value=self.e6_dmg_per_greed * stacks,
            duration_type=BuffDuration.PERMANENT,
            duration_count=-1,
            source_unit=char.unit_id,
            stack_rule=StackRule.NO_STACK_SAME_NAME,
        ))

    def _apply_e4_atk_buff(self, sim: BattleSimulator, char: CharacterUnit) -> None:
        """E4：施放终结技时攻击力提高 #1，持续 #2 回合。"""
        if self.e4_atk_buff <= 0:
            return
        char.buff_mgr.add(Buff(
            id="ashveil_e4_atk",
            name="切记，不必咀嚼真相",
            stat="atk_pct",
            value=self.e4_atk_buff,
            duration_type=BuffDuration.TURNS_SELF_START,
            duration_count=self.e4_atk_turns,
            source_unit=char.unit_id,
            stack_rule=StackRule.NO_STACK_SAME_NAME,
        ))

    def _bait(self, sim: BattleSimulator) -> EnemyState | None:
        """当前饲饵敌人实例。"""
        for enemy in sim.enemies:
            if enemy.unit_id == self.bait_unit_id:
                return enemy
        return None

    def _lowest_hp_enemy(self, sim: BattleSimulator) -> EnemyState | None:
        """当前场上生命值最低的敌方单体（无敌人返回 None）。"""
        if not sim.enemies:
            return None
        return min(sim.enemies, key=lambda e: e.current_hp)

    def _follow_up_attack(
        self,
        sim: BattleSimulator,
        char: CharacterUnit,
        target: EnemyState | None,
        multiplier: float,
        notes: str,
        energy_recover: float = 0.0,
        transfer_on_kill: bool = False,
    ) -> ActionLog | None:
        """打一次追加攻击（一次追击分为 10 段，独立日志，不推进队列）。

        用户确认：一次追击分 10 段造成伤害，10 段合计削韧为 5，
        因此每段伤害倍率 = 总倍率 / 10，每段削韧 = 0.5。

        transfer_on_kill: 终结技强化追击的“致命攻击转移”——某段击杀饲饵后，
        剩余段与后续婪酣追击继续攻击新饲饵。

        Returns: 本次追击的日志（目标无效 / 倍率 0 时返回 None）
        """
        if target is None or multiplier <= 0:
            return None
        log = sim.make_follow_up_log(char, target, notes=notes)
        follow_token = sim.action_token
        segment_multiplier = multiplier / 10.0
        segment_toughness = 5.0 / 10.0
        current_target = target
        for _ in range(10):
            if current_target is None or current_target.is_dead:
                current_target = self._bait(sim) if transfer_on_kill else None
            if current_target is None:
                break
            effect = SkillEffect(
                damage_type=DamageType.NORMAL,
                multiplier=segment_multiplier,
                toughness_damage=segment_toughness,
                element=ELEMENT,
            )
            sim.deal_damage(
                char, current_target, effect,
                skill_type=SkillType.FOLLOW_UP, log=log,
            )
        # 追加攻击回能（走能量恢复效率乘区）：暂存到本次行动动画播到一半时发放
        if energy_recover:
            sim.defer_energy(char, energy_recover, log=log)
        # 同步日志快照（回能/SP 变化发生在打伤害前后；延迟回能在发放时刷新）
        log.energy_after = char.energy
        log.sp_after = sim.sp.current
        # 独立行动结束：通知其他模块做"攻击后"收尾（如缇宝结界附加伤害）
        sim.flush_extra_action(char, log, follow_token)
        return log
