"""三张已实现光锥的效果测试。"""

from __future__ import annotations

import pytest

from src.core.lightcones import get_module_cls
from src.core.lightcones.blaze_23059 import BlazeRebornModule
from src.core.lightcones.flower_23038 import FlowerOfTimeModule
from src.core.lightcones.lie_23056 import LieFinaleModule
from src.core.lightcones.rainbow_23042 import RainbowSkyModule
from src.core.simulator import ActionEntry, BattleSimulator, CharacterUnit, EnemyState
from src.core.skill import Skill, SkillType
from src.core.stats import BaseStats, StatBonus


def _make_owner(
    lc_id: str,
    params: list[float],
    *,
    unit_id: str = "c1",
    energy_max: float = 200.0,
) -> tuple[CharacterUnit, BattleSimulator]:
    char = CharacterUnit(
        unit_id=unit_id,
        name=unit_id,
        path="Rogue",
        element="Thunder",
        level=80,
        char_id="",
    )
    char.base_stats = BaseStats(
        hp_base=5000, atk_base=1000, spd_base=100,
        energy_max=energy_max, crit_rate=0.05, crit_dmg=0.5,
    )
    char.bonus_stats = StatBonus()
    char.lightcone_id = lc_id
    char.lightcone_rank = 1
    char.lightcone_params = list(params)
    enemy = EnemyState(
        unit_id="e1", name="木桩",
        max_hp=100000, current_hp=100000,
        max_toughness=100, current_toughness=100,
        weakness_elements=["Thunder"], speed=1,
    )
    sim = BattleSimulator(characters=[char], enemies=[enemy])
    sim.setup()
    return char, sim


class TestRegistry:
    def test_registered(self):
        assert get_module_cls("23056") is LieFinaleModule
        assert get_module_cls("23059") is BlazeRebornModule
        assert get_module_cls("23038") is FlowerOfTimeModule
        assert get_module_cls("23042") is RainbowSkyModule


class TestLieFinale:
    PARAMS = [0.18, 4, 3, 0.4, 0.2]

    def test_battle_start_shadow(self):
        char, sim = _make_owner("23056", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        # 暴击率常驻已计入局外面板，战斗中不再重复挂载
        assert char.final_stats().crit_rate == pytest.approx(0.05)
        assert not any(b.id == "lc23056_crit_rate" for b in char.buff_mgr.buffs)
        assert any(b.id == "lc23056_shadow_atk" for b in char.buff_mgr.buffs)
        assert module.shadow_active
        assert sim.enemies[0].vulnerability == pytest.approx(0.2)

    def test_follow_up_grants_shadow_every_4(self):
        char, sim = _make_owner("23056", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        enemy = sim.enemies[0]
        module.shadow_active = False
        module._sync_vuln(sim)
        assert enemy.vulnerability == 0.0
        for token in range(1, 4):
            module.on_attack_hit(
                sim, char, char, SkillType.FOLLOW_UP, enemy, 100, None, token,
            )
        assert module.follow_up_count == 3
        module.on_attack_hit(
            sim, char, char, SkillType.FOLLOW_UP, enemy, 100, None, 4,
        )
        assert module.follow_up_count == 0
        assert module.shadow_active
        assert enemy.vulnerability == pytest.approx(0.2)

    def test_simulator_deal_damage_dispatches_hook(self):
        """sim.deal_damage 必须按 LightconeModule 签名分发光锥钩子。"""
        from src.core.damage import DamageType
        from src.core.skill import SkillEffect

        char, sim = _make_owner("23056", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        enemy = sim.enemies[0]
        log = sim.make_follow_up_log(char, enemy, notes="回归")
        effect = SkillEffect(
            damage_type=DamageType.NORMAL, multiplier=1.0,
            toughness_damage=0, element="Thunder",
        )
        sim.deal_damage(
            char, enemy, effect,
            skill_type=SkillType.FOLLOW_UP, log=log,
        )
        assert module.follow_up_count == 1

    def test_attack_percent_buffs_use_white_base_attack(self):
        """进战后攻击% buff 只乘白字攻击，不乘面板总攻击。"""
        char = CharacterUnit(
            unit_id="c1", name="c1", path="Rogue", element="Thunder", level=80,
        )
        char.base_stats = BaseStats(atk_base=1000, spd_base=100, energy_max=100)
        char.bonus_stats = StatBonus(atk_pct=1.0, atk_flat=500.0)
        char.lightcone_id = "23056"
        char.lightcone_rank = 1
        char.lightcone_params = list(self.PARAMS)
        enemy = EnemyState(
            unit_id="e1", name="木桩",
            max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100,
            weakness_elements=["Thunder"], speed=1,
        )
        sim = BattleSimulator(characters=[char], enemies=[enemy])
        sim.setup()
        # 面板 = 1000*(1+1)+500 = 2500；影噬 +40% 只作用于白字 1000
        assert char.final_stats().atk == pytest.approx(1000 * (1 + 1 + 0.4) + 500)

    def test_duplicate_vuln_does_not_stack(self):
        chars = []
        for uid in ("c1", "c2"):
            char = CharacterUnit(
                unit_id=uid, name=uid, path="Rogue", element="Thunder", level=80,
            )
            char.base_stats = BaseStats(hp_base=5000, atk_base=1000, spd_base=100)
            char.bonus_stats = StatBonus()
            char.lightcone_id = "23056"
            char.lightcone_rank = 1
            char.lightcone_params = list(self.PARAMS)
            chars.append(char)
        enemy = EnemyState(
            unit_id="e1", name="木桩",
            max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100,
            weakness_elements=["Thunder"], speed=1,
        )
        sim = BattleSimulator(characters=chars, enemies=[enemy])
        sim.setup()
        assert sim.enemies[0].vulnerability == pytest.approx(0.2)


class TestBlazeReborn:
    PARAMS = [0.3, 20, 2, 0.3, 0.3]

    def test_hp_and_energy_once(self):
        char, sim = _make_owner("23059", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        # 生命上限常驻已计入局外面板，战斗中不再重复挂载
        assert char.final_stats().hp == pytest.approx(5000)
        char.energy = 0
        module.on_turn_start(sim, char)
        assert char.energy == 20
        module.on_turn_start(sim, char)
        assert char.energy == 20

    def test_purgatory_crit_damage_taken(self):
        char, sim = _make_owner("23059", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        enemy = sim.enemies[0]
        skill = Skill(id="s", name="战技", skill_type=SkillType.SKILL)
        module.on_skill_end(sim, char, skill, None, enemy, None)
        assert enemy.crit_dmg_taken == pytest.approx(0.3)
        assert enemy.crit_dmg_taken_by_unit["c1"] == pytest.approx(0.3)
        # 敌方行动 1 次：剩余 1 回合
        module.on_enemy_act(sim, char, enemy, None)
        assert enemy.crit_dmg_taken == pytest.approx(0.3)
        # 敌方行动 2 次：炼狱消失
        module.on_enemy_act(sim, char, enemy, None)
        assert enemy.crit_dmg_taken == pytest.approx(0.0)
        assert enemy.crit_dmg_taken_by_unit.get("c1", 0.0) == pytest.approx(0.0)


class TestFlowerOfTime:
    PARAMS = [0.36, 12, 2, 0.48, 21, 2]

    def test_battle_start_energy_oracle_and_team_crit(self):
        char, sim = _make_owner("23038", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        assert char.energy == pytest.approx(21)
        # 装备者暴伤常驻已计入局外面板；这里只验证全队谕示暴伤
        assert char.final_stats().crit_dmg == pytest.approx(0.5 + 0.48)
        assert module.oracle_active

    def test_follow_up_energy_and_refresh(self):
        char, sim = _make_owner("23038", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        enemy = sim.enemies[0]
        before = char.energy
        module.on_attack_hit(
            sim, char, char, SkillType.FOLLOW_UP, enemy, 100, None, 1,
        )
        sim.flush_pending_energy()  # 行动结束（无动画）：发放延迟回能
        assert char.energy == pytest.approx(before + 12)
        # 重复同一行动不重复回能
        module.on_attack_hit(
            sim, char, char, SkillType.FOLLOW_UP, enemy, 100, None, 1,
        )
        sim.flush_pending_energy()
        assert char.energy == pytest.approx(before + 12)

    def test_follow_up_energy_deferred_until_flush(self):
        """追加攻击回能 12 点先暂存，等本次行动动画播完才发放。"""
        char, sim = _make_owner("23038", self.PARAMS)
        module = sim.lightcone_modules[char.unit_id]
        enemy = sim.enemies[0]
        before = char.energy
        module.on_attack_hit(
            sim, char, char, SkillType.FOLLOW_UP, enemy, 100, None, 1,
        )
        assert char.energy == pytest.approx(before)   # 动画未播完：不回能
        assert sim._pending_energy
        sim.flush_pending_energy()
        assert char.energy == pytest.approx(before + 12)


class TestPanelFirstSentence:
    def test_lightcone_panel_bonus(self):
        """光锥第一句常驻加成写入局外面板，且不重复进战斗。"""
        from src.core.freesr import apply_lightcone_panel_bonus
        from src.core.stats import BaseStats, StatBonus

        base = BaseStats(hp_base=1000, atk_base=1000, spd_base=100,
                         crit_rate=0.05, crit_dmg=0.5)
        bonus = StatBonus()
        final = apply_lightcone_panel_bonus(
            base, bonus, "23056", [0.18, 4, 3, 0.4, 0.2],
        )
        assert bonus.crit_rate == pytest.approx(0.18)
        assert final.crit_rate == pytest.approx(0.05 + 0.18)


class TestRainbowSky:
    PARAMS = [0.18, 0.01, 0.0, 0.18, 2, 2.5]

    def _sim(self):
        owner = CharacterUnit(unit_id="c1", name="风堇", path="Memory", element="Wind", level=80)
        owner.base_stats = BaseStats(hp_base=5000, spd_base=100, energy_max=140)
        owner.bonus_stats = StatBonus()
        owner.lightcone_id = "23042"
        owner.lightcone_rank = 1
        owner.lightcone_params = list(self.PARAMS)
        ally = CharacterUnit(unit_id="ally", name="队友", path="Rogue", element="Thunder", level=80)
        ally.base_stats = BaseStats(hp_base=5000, spd_base=100)
        ally.bonus_stats = StatBonus()
        enemy = EnemyState(
            unit_id="e1", name="木桩",
            max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100,
            weakness_elements=["Wind"], speed=0,
        )
        sim = BattleSimulator(characters=[owner, ally], enemies=[enemy])
        sim.setup()
        return owner, sim, sim.lightcone_modules[owner.unit_id]

    def test_consume_and_extra_damage(self):
        from src.core.skill import Skill, SkillType

        owner, sim, module = self._sim()
        ally = sim.characters[1]
        before_owner = owner.current_hp
        before_ally = ally.current_hp
        skill = Skill(id="s", name="战技", skill_type=SkillType.SKILL)
        module.on_skill_cast(sim, owner, skill, None, sim.enemies[0], None)
        assert owner.current_hp == pytest.approx(before_owner * 0.99)
        assert ally.current_hp == pytest.approx(before_ally * 0.99)
        consumed = before_owner * 0.01 + before_ally * 0.01
        assert module.consumed_total == pytest.approx(consumed)
        enemy_hp_before = sim.enemies[0].current_hp
        # 忆灵技"施放时"先施加易伤（本体 / 触发的追击 / 附加伤害都能吃到）
        module.on_memo_skill_cast(sim, owner)
        assert sim.enemies[0].vulnerability == pytest.approx(0.18)
        module.on_memo_skill_end(sim, owner)
        assert sim.enemies[0].current_hp < enemy_hp_before
        assert module.consumed_total == 0

    def test_extra_damage_written_to_memo_log(self):
        """光锥附加伤害计入忆灵技日志（伤害明细里能看到这一段）。"""
        from src.core.skill import Skill, SkillType

        owner, sim, module = self._sim()
        log = sim.make_follow_up_log(
            owner, sim.enemies[0], notes="忆灵技", action_type="memo_skill",
        )
        skill = Skill(id="s", name="战技", skill_type=SkillType.SKILL)
        module.on_skill_cast(sim, owner, skill, None, sim.enemies[0], None)
        consumed = module.consumed_total
        module.on_memo_skill_end(sim, owner, log)
        assert len(log.damage_records) == 1
        record = log.damage_records[0]
        assert log.total_damage == pytest.approx(record.value)
        assert record.value > 0
        # 附加伤害基础值 = 生命值消耗总量 × #6（参数 2.5 = 250%）
        assert record.breakdown.base_stat_value == pytest.approx(consumed * 2.5)
        assert record.breakdown.base_stat_label == "固定值"
