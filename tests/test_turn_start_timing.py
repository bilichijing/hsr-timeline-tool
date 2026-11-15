"""「回合开始」结算时机测试。

约定：交互模式下「推进到该行动者」时就执行回合开始结算（buff 持续回合 -1 +
on_turn_start 钩子），而不是等玩家按 Q/E 施放技能时才执行；每个回合只执行一次。
"""

import pytest

from src.core.buff import Buff, BuffDuration, StackRule
from src.core.damage import DamageType
from src.core.simulator import BattleSimulator, CharacterUnit, EnemyState, PlayerAction
from src.core.skill import Skill, SkillEffect, SkillType
from src.core.stats import BaseStats


def _make_char(unit_id: str = "c1", speed: float = 100.0) -> CharacterUnit:
    char = CharacterUnit(
        unit_id=unit_id,
        name=unit_id,
        path="Rogue",
        element="Thunder",
        level=80,
    )
    char.base_stats = BaseStats(atk_base=1000, spd_base=speed, energy_max=100)
    char.skills = {
        f"{unit_id}_normal": Skill(
            id=f"{unit_id}_normal",
            name="普攻",
            skill_type=SkillType.NORMAL,
            sp_cost=-1,
            energy_recover=20,
            effects=[SkillEffect(
                damage_type=DamageType.NORMAL,
                multiplier=1.0,
                toughness_damage=10,
                element="Thunder",
            )],
        ),
    }
    return char


def _make_sim(*chars: CharacterUnit) -> BattleSimulator:
    enemy = EnemyState(
        unit_id="e1",
        name="木桩",
        max_hp=100000,
        current_hp=100000,
        max_toughness=100,
        current_toughness=100,
        weakness_elements=["Thunder"],
        speed=0,
    )
    sim = BattleSimulator(characters=list(chars), enemies=[enemy], max_av=1000)
    sim.setup()
    return sim


def _add_self_start_buff(char: CharacterUnit, turns: int = 3) -> Buff:
    """加一个「自身回合开始 -1」的 buff（如神启 / 雨过天晴）。"""
    buff = Buff(
        id="test_turns",
        name="测试回合 buff",
        stat="res_pen",
        value=0.1,
        duration_type=BuffDuration.TURNS_SELF_START,
        duration_count=turns,
        source_unit=char.unit_id,
        stack_rule=StackRule.NO_STACK_SAME_NAME,
    )
    char.buff_mgr.add(buff)
    return buff


class _TurnStartStub:
    """最小模块桩：统计 on_turn_start 调用次数。"""

    def __init__(self) -> None:
        self.calls = 0

    def on_turn_start(self, sim, char) -> None:
        self.calls += 1


class TestTurnStartTiming:
    def test_advance_ticks_turns_before_action(self):
        """推进到该行动者时就扣 1 回合（玩家还没选技能）。"""
        char = _make_char()
        sim = _make_sim(char)
        buff = _add_self_start_buff(char, turns=3)
        assert buff.duration_count == 3
        sim.advance_av()
        assert sim.pending_av_actor == char.unit_id
        assert buff.duration_count == 2

    def test_step_does_not_tick_again(self):
        """随后施放技能不会重复扣减（每回合只结算一次）。"""
        char = _make_char()
        sim = _make_sim(char)
        buff = _add_self_start_buff(char, turns=3)
        sim.advance_av()
        sim.step(PlayerAction(unit_id=char.unit_id, skill_type=SkillType.NORMAL, target_id="e1"))
        assert buff.duration_count == 2

    def test_advance_is_idempotent(self):
        """重复推进到同一行动者不重复扣减。"""
        char = _make_char()
        sim = _make_sim(char)
        buff = _add_self_start_buff(char, turns=3)
        sim.advance_av()
        assert sim.advance_av() == 0.0
        assert buff.duration_count == 2

    def test_turn_start_hook_fires_once_per_turn(self):
        """on_turn_start 钩子：推进时触发 1 次，施放技能不再重复。"""
        char = _make_char()
        sim = _make_sim(char)
        stub = _TurnStartStub()
        sim.char_modules[char.unit_id] = stub
        sim.advance_av()
        assert stub.calls == 1
        sim.step(PlayerAction(unit_id=char.unit_id, skill_type=SkillType.NORMAL, target_id="e1"))
        assert stub.calls == 1
        # 下一个回合：再推进 → 第 2 次
        sim.advance_av()
        assert stub.calls == 2

    def test_other_characters_advance_does_not_tick_their_buff(self):
        """推进到别人时，自己的回合 buff 不扣（只有自己的回合开始才 tick）。"""
        c1 = _make_char("c1", speed=100)
        c2 = _make_char("c2", speed=90)
        sim = _make_sim(c1, c2)
        buff = _add_self_start_buff(c1, turns=3)
        sim.advance_av()                      # 轮到 c1（最快）
        assert sim.pending_av_actor == "c1"
        assert buff.duration_count == 2
        sim.step(PlayerAction(unit_id="c1", skill_type=SkillType.NORMAL, target_id="e1"))
        sim.advance_av()                      # 轮到 c2
        assert sim.pending_av_actor == "c2"
        assert buff.duration_count == 2       # c1 的 buff 没被扣

    def test_snapshot_restores_turn_start_state(self):
        """快照回溯：撤销推进后 buff 回合数与"已结算"标记一起还原。"""
        char = _make_char()
        sim = _make_sim(char)
        buff = _add_self_start_buff(char, turns=3)
        snap = sim.snapshot()
        sim.advance_av()
        assert buff.duration_count == 2
        sim.restore(snap)
        restored = next(b for b in sim.characters[0].buff_mgr.buffs if b.id == "test_turns")
        assert restored.duration_count == 3
        assert sim._turn_started_unit is None
        # 重新推进仍然可以正常扣减
        sim.advance_av()
        again = next(b for b in sim.characters[0].buff_mgr.buffs if b.id == "test_turns")
        assert again.duration_count == 2


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
