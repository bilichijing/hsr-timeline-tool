"""伤害乘区明细（DamageBreakdown）单元测试。

目的：
- `damage_breakdown(ctx).final` 必须与 `calculate_damage(ctx)` 完全一致
  （两者共用同一套乘区计算，防止后续改公式时出现分叉）；
- 模拟器结算时把乘区快照写进 `DamageRecord.breakdown`（UI 双击展开用）。
"""

import pytest

from src.core.character_factory import make_preset_character
from src.core.damage import (
    DamageContext,
    DamageType,
    DefenseContext,
    calculate_damage,
    damage_breakdown,
)
from src.core.simulator import BattleSimulator, EnemyState, PlayerAction
from src.core.skill import SkillType


def _stats(**overrides):
    """构造攻击者面板快照（overrides 直接覆盖最终字段，含笑点等动态字段）。"""
    char = make_preset_character("c1", "测试", "Rogue", "Fire", spd=100)
    stats = char.final_stats()
    for key, value in overrides.items():
        setattr(stats, key, value)
    return stats


def _ctx(damage_type: DamageType, **overrides) -> DamageContext:
    base = dict(
        damage_type=damage_type,
        element="Fire",
        base_value=1000.0,
        attacker_stats=_stats(dmg_bonus=0.2, crit_rate=0.5, crit_dmg=1.0,
                              break_effect=0.5, elation_dmg=0.3, laugh_bonus=0.1,
                              laugh_point=40, good_joke=80),
        is_weakness=True,
        is_broken=False,
        vulnerability=0.15,
        dmg_bonus=0.05,
        weakness=0.1,
        damage_reductions=[0.1],
        is_crit=True,
        crit_rate=0.5,
        crit_dmg=1.0,
        break_effect=0.2,
        break_dmg_bonus=0.1,
        toughness_max=120,
        actual_toughness_reduced=10,
        super_break_multiplier=1.5,
        elation_multiplier=1.0,
        is_elation_skill=False,
        defense_ctx=DefenseContext(attacker_level=80, defender_level=80, def_reduce=0.1),
    )
    base.update(overrides)
    return DamageContext(**base)


ALL_TYPES = [
    DamageType.NORMAL,
    DamageType.BREAK,
    DamageType.SUPER_BREAK,
    DamageType.DOT,
    DamageType.ELATION,
    DamageType.TRUE,
]


class TestBreakdownMatchesFormula:
    @pytest.mark.parametrize("damage_type", ALL_TYPES)
    def test_final_equals_calculate_damage(self, damage_type):
        ctx = _ctx(damage_type)
        assert damage_breakdown(ctx).final == pytest.approx(calculate_damage(ctx))

    def test_normal_zones(self):
        ctx = _ctx(DamageType.NORMAL)
        b = damage_breakdown(ctx)
        assert b.dmg_zone == pytest.approx(1 + ctx.attacker_stats.dmg_bonus + 0.05)
        assert b.vuln_zone == pytest.approx(1.15)
        assert b.weak_zone == pytest.approx(0.9)
        assert b.crit == pytest.approx(2.0)          # is_crit=True → 1 + crit_dmg
        assert b.resistance == pytest.approx(1.0)    # 弱点 + 无穿透
        assert b.final > 0

    def test_break_zones(self):
        b = damage_breakdown(_ctx(DamageType.BREAK))
        assert b.notes["element_multiplier"] == pytest.approx(2.0)  # 火属性击破倍率
        assert b.break_effect_zone == pytest.approx(1 + 0.5 + 0.2)
        assert b.break_bonus_zone == pytest.approx(1.1)
        assert b.crit == pytest.approx(1.0)          # 击破不吃暴击

    def test_super_break_uses_toughness_reduced(self):
        b = damage_breakdown(_ctx(DamageType.SUPER_BREAK))
        assert b.notes["toughness_reduced"] == pytest.approx(10)
        assert b.notes["super_break_multiplier"] == pytest.approx(1.5)

    def test_elation_laugh_zone(self):
        b = damage_breakdown(_ctx(DamageType.ELATION))
        assert b.notes["laugh_source"] == pytest.approx(1.0)   # 非欢愉技 → 好活当赏
        assert b.laugh_zone == pytest.approx(1 + 80 * 5 / (80 + 240))
        assert b.elation_zone == pytest.approx(1.3)

    def test_true_damage_ignores_zones(self):
        ctx = _ctx(DamageType.TRUE)
        b = damage_breakdown(ctx)
        assert b.final == pytest.approx(1000.0)
        assert b.dmg_zone == pytest.approx(1.0)
        assert b.defense == pytest.approx(1.0)


class TestRecordBreakdown:
    def _sim(self):
        char = make_preset_character("c1", "甲", "Knight", "Fire", spd=100, hp=10000)
        enemy = EnemyState(
            unit_id="e1", name="木桩", max_hp=1_000_000, current_hp=1_000_000,
            max_toughness=10, current_toughness=10,
            weakness_elements=["Fire"], speed=0,
        )
        sim = BattleSimulator(characters=[char], enemies=[enemy], max_av=300)
        sim.setup()
        return sim

    def test_record_stores_breakdown(self):
        sim = self._sim()
        sim.step(PlayerAction(unit_id="c1", skill_type=SkillType.NORMAL, target_id="e1"))
        log = sim.logs[-1]
        assert log.damage_records
        record = log.damage_records[0]
        assert record.breakdown is not None
        assert record.breakdown.final == pytest.approx(record.value)

    def test_break_record_stores_breakdown(self):
        """击破那一段也要带乘区（韧性上限 10 → 一击破韧）。"""
        sim = self._sim()
        sim.step(PlayerAction(unit_id="c1", skill_type=SkillType.SKILL, target_id="e1"))
        log = sim.logs[-1]
        break_records = [
            r for r in log.damage_records if r.damage_type == DamageType.BREAK
        ]
        assert break_records, "应触发击破伤害"
        assert break_records[0].breakdown is not None
        assert break_records[0].breakdown.final == pytest.approx(break_records[0].value)
        assert break_records[0].breakdown.notes["element_multiplier"] == pytest.approx(2.0)


class TestBaseValueComposition:
    """基础值拆分为「面板数值 × 技能倍率」（UI 分开显示）。"""

    def _sim(self):
        char = make_preset_character("c1", "甲", "Knight", "Fire", spd=100, hp=12000)
        enemy = EnemyState(
            unit_id="e1", name="木桩", max_hp=1_000_000, current_hp=1_000_000,
            max_toughness=300, current_toughness=300,
            weakness_elements=["Fire"], speed=0,
        )
        sim = BattleSimulator(characters=[char], enemies=[enemy], max_av=300)
        sim.setup()
        return sim, char, enemy

    def _record(self, sim, char, enemy, effect, skill_type=SkillType.NORMAL):
        log = sim.make_follow_up_log(char, enemy, notes="测试")
        sim.deal_damage(char, enemy, effect, skill_type=skill_type, log=log)
        return log.damage_records[-1]

    def test_attack_scaling(self):
        from src.core.damage import DamageType as DT
        from src.core.skill import SkillEffect

        sim, char, enemy = self._sim()
        rec = self._record(sim, char, enemy, SkillEffect(
            damage_type=DT.NORMAL, multiplier=2.0, toughness_damage=0, element="Fire",
        ))
        b = rec.breakdown
        assert b.base_stat_label == "攻击力"
        assert b.base_stat_value == pytest.approx(char.final_stats().atk)
        assert b.base_multiplier == pytest.approx(2.0)
        assert b.base_value == pytest.approx(b.base_stat_value * b.base_multiplier)

    def test_hp_scaling(self):
        from src.core.damage import DamageType as DT
        from src.core.skill import SkillEffect

        sim, char, enemy = self._sim()
        rec = self._record(sim, char, enemy, SkillEffect(
            damage_type=DT.NORMAL, multiplier=0.3, base_stat="hp",
            toughness_damage=0, element="Fire",
        ))
        b = rec.breakdown
        assert b.base_stat_label == "生命上限"
        assert b.base_stat_value == pytest.approx(char.final_stats().hp)
        assert b.base_value == pytest.approx(b.base_stat_value * 0.3)

    def test_fixed_base_value(self):
        from src.core.damage import DamageType as DT
        from src.core.skill import SkillEffect

        sim, char, enemy = self._sim()
        rec = self._record(sim, char, enemy, SkillEffect(
            damage_type=DT.NORMAL, multiplier=1.0, fixed_base_value=500.0,
            toughness_damage=0, element="Fire",
        ))
        b = rec.breakdown
        assert b.base_stat_label == "固定值"
        assert b.base_stat_value == pytest.approx(500.0)
        assert b.base_multiplier == pytest.approx(1.0)
        assert b.base_value == pytest.approx(500.0)