"""技能动画窗口与终结技插队测试（交互模式）。

规则（与用户确认的口径）：
- 动画时长按技能类型全局配置，``Skill.anim_time`` 可单独覆盖；只作"可插入终结技"的
  窗口长度，不推进行动值（AV）；
- 窗口在「主伤害 + 追击链」结算完毕之后打开，回合结束结算（buff tick / on_turn_end /
  队列推进）被延迟到窗口关闭时执行；
- 窗口内可插入任意数量终结技，插入点即窗口位置（回合结束结算之前）；
- 窗口按真实时间倒计时，超时自动结束该回合。
"""

from __future__ import annotations

import pytest

from src.core.character_factory import make_preset_character
from src.core.simulator import BattleSimulator, EnemyState, PlayerAction
from src.core.skill import (
    ANIM_TIME_KEYS,
    ANIM_TIME_LABELS,
    DEFAULT_ANIM_TIMES,
    Skill,
    SkillType,
)


def _enemy() -> EnemyState:
    return EnemyState(
        unit_id="enemy1",
        name="木桩",
        max_toughness=120,
        current_toughness=120,
        weakness_elements=["Fire"],
        level=80,
        speed=0.0,               # 木桩不进行动队列
        resistance={},
        max_hp=1_000_000,
    )


def _sim(
    *,
    anim_enabled: bool = True,
    anim_times: dict[str, float] | None = None,
    energy: float = 0.0,
) -> BattleSimulator:
    # 两人小队：队列推进后才能观察到"下个行动者换人"
    chars = [
        make_preset_character("char1", "甲", "Knight", "Fire", spd=100, hp=10000),
        make_preset_character("char2", "乙", "Knight", "Fire", spd=90, hp=10000),
    ]
    sim = BattleSimulator(
        characters=chars,
        enemies=[_enemy()],
        max_av=300.0,
        initial_sp=3,
        anim_enabled=anim_enabled,
        anim_times=dict(anim_times if anim_times is not None else DEFAULT_ANIM_TIMES),
    )
    sim.setup()
    chars[0].energy = energy  # setup() 会按 initial_energy 重置，这里覆盖
    return sim


def _act(sim: BattleSimulator, skill_type=SkillType.NORMAL):
    """推进到当前行动者并执行一次技能（交互流程）。"""
    sim.advance_av()
    actor = sim.action_queue.next_actor()
    action = PlayerAction(unit_id=actor.unit_id, skill_type=skill_type, target_id="enemy1")
    return sim.step(action)


# ── 配置 / 取值 ───────────────────────────────────────────


class TestAnimConfig:
    def test_skill_default_anim_time_is_none(self):
        skill = Skill(id="s1", name="普攻", skill_type=SkillType.NORMAL)
        assert skill.anim_time is None

    def test_default_times_cover_ui_keys(self):
        for key in ANIM_TIME_KEYS:
            assert key in DEFAULT_ANIM_TIMES
            assert key in ANIM_TIME_LABELS
            assert DEFAULT_ANIM_TIMES[key] >= 0

    def test_anim_time_for_uses_global_then_override(self):
        sim = _sim(anim_times={"normal": 1.5, "skill": 0.0})
        normal = Skill(id="a", name="普攻", skill_type=SkillType.NORMAL)
        assert sim.anim_time_for(normal) == pytest.approx(1.5)

        normal.anim_time = 0.25
        assert sim.anim_time_for(normal) == pytest.approx(0.25)

        # 未配置的类型 → 0（无动画）
        talent = Skill(id="b", name="天赋", skill_type=SkillType.TALENT)
        assert sim.anim_time_for(talent) == pytest.approx(0.0)

    def test_negative_override_clamped_to_zero(self):
        sim = _sim()
        skill = Skill(id="c", name="普攻", skill_type=SkillType.NORMAL, anim_time=-1.0)
        assert sim.anim_time_for(skill) == 0.0


# ── 窗口打开 / 关闭 ──────────────────────────────────────


class TestAnimationWindow:
    def test_window_opens_after_action(self):
        sim = _sim(anim_times={"normal": 1.0})
        log = _act(sim)
        assert log is not None
        assert sim.is_anim_playing
        window = sim.anim_window
        assert window is not None
        assert window.unit_id == "char1"
        assert window.skill_type == "normal"
        assert window.duration == pytest.approx(1.0)
        assert window.remaining == pytest.approx(1.0)
        assert window.insertions == 0
        assert log.total_damage > 0

    def test_window_closed_when_disabled(self):
        sim = _sim(anim_enabled=False, anim_times={"normal": 1.0})
        _act(sim)
        assert not sim.is_anim_playing

    def test_zero_duration_means_no_window(self):
        sim = _sim(anim_times={"normal": 0.0})
        _act(sim)
        assert not sim.is_anim_playing
        # 回合已结束：队列推进，下个行动者不是自己
        assert sim.action_queue.next_actor().unit_id != "char1"

    def test_remainder_reported(self):
        sim = _sim(anim_times={"normal": 1.0})
        _act(sim)
        sim.tick_animation(0.4)
        assert sim.anim_window is not None
        assert sim.anim_window.remaining == pytest.approx(0.6)
        assert sim.anim_window.elapsed == pytest.approx(0.4)

    def test_tick_without_window_is_noop(self):
        sim = _sim()
        assert sim.tick_animation(0.5) is False

    def test_timeout_closes_window_and_ends_turn(self):
        sim = _sim(anim_times={"normal": 1.0})
        _act(sim)
        assert sim.tick_animation(0.5) is False
        assert sim.is_anim_playing
        assert sim.tick_animation(0.5) is True
        assert not sim.is_anim_playing
        # 回合结束：行动队列已推进
        assert sim.action_queue.next_actor().unit_id != "char1"

    def test_manual_finish_is_idempotent(self):
        sim = _sim(anim_times={"normal": 1.0})
        _act(sim)
        assert sim.finish_animation() is True
        assert not sim.is_anim_playing
        # 再调用不应重复结算（队列只推进一次）
        before = sim.action_queue.next_actor().unit_id
        assert sim.finish_animation() is False
        assert sim.action_queue.next_actor().unit_id == before

    def test_step_while_window_open_finishes_it_first(self):
        sim = _sim(anim_times={"normal": 1.0})
        _act(sim)
        assert sim.is_anim_playing
        assert sim.anim_window.unit_id == "char1"
        # 不手动结束就再次 step：旧窗口先收尾（回合结束），再由新的当前行动者行动
        sim.step(PlayerAction(unit_id="char2", skill_type=SkillType.NORMAL, target_id="enemy1"))
        assert sim.is_anim_playing           # 新行动又开了窗口
        assert sim.anim_window.unit_id == "char2"


# ── 终结技插入 ───────────────────────────────────────────


class TestUltInsertion:
    def _ready_sim(self, energy: float = 200.0) -> BattleSimulator:
        sim = _sim(anim_times={"normal": 1.0, "ultra": 2.0}, energy=energy)
        sim.characters[0].energy = energy
        return sim

    def test_ult_inside_window_counts_and_logs(self):
        sim = self._ready_sim()
        _act(sim)
        main_logs = len(sim.logs)
        log = sim.execute_ultra(0, target_id="enemy1")
        assert log is not None
        assert len(sim.logs) == main_logs + 1
        assert sim.anim_window is not None
        assert sim.anim_window.insertions == 1
        # 插队不推进队列、不结束窗口
        assert sim.is_anim_playing

    def test_multiple_insertions_allowed(self):
        sim = self._ready_sim(energy=400.0)
        _act(sim)
        for _ in range(2):
            sim.characters[0].energy = 400.0
            assert sim.execute_ultra(0, target_id="enemy1") is not None
        assert sim.anim_window is not None
        assert sim.anim_window.insertions == 2

    def test_ult_inserted_before_turn_end(self):
        """插入的终结技排在主行动之后、回合结束（队列推进）之前。"""
        sim = self._ready_sim()
        _act(sim)
        actor_before = sim.action_queue.next_actor().unit_id
        sim.execute_ultra(0, target_id="enemy1")
        # 回合尚未结束：队列仍未推进（当前行动者还是自己）
        assert sim.action_queue.next_actor().unit_id == actor_before == "char1"
        # 结束动画后才推进
        sim.finish_animation()
        assert sim.action_queue.next_actor().unit_id != "char1"

    def test_ult_outside_window_does_not_count(self):
        sim = self._ready_sim()
        log = sim.execute_ultra(0, target_id="enemy1")
        assert log is not None
        assert sim.anim_window is None


# ── 与一次性模拟 / 快照的交互 ────────────────────────────


class TestAnimWithRunAndSnapshot:
    def test_run_ignores_animation(self):
        sim = _sim(anim_enabled=True, anim_times={"normal": 1.0, "skill": 1.0})
        result = sim.run()
        assert result.logs
        assert not sim.is_anim_playing
        # run() 结束后恢复原设置，便于继续交互
        assert sim.anim_enabled is True

    def test_run_temporarily_disables_windows(self):
        sim = _sim(anim_enabled=True, anim_times={"normal": 1.0})
        _act(sim)
        assert sim.is_anim_playing
        sim.run()
        assert not sim.is_anim_playing

    def test_snapshot_restores_open_window(self):
        sim = _sim(anim_times={"normal": 1.0})
        _act(sim)
        snap = sim.snapshot()
        remaining = sim.anim_window.remaining
        sim.tick_animation(0.6)
        assert sim.anim_window is not None
        sim.restore(snap)
        assert sim.is_anim_playing
        assert sim.anim_window is not None
        assert sim.anim_window.remaining == pytest.approx(remaining)

    def test_snapshot_restores_closed_window(self):
        sim = _sim(anim_times={"normal": 1.0})
        snap = sim.snapshot()          # 窗口尚未打开
        _act(sim)
        sim.finish_animation()
        sim.restore(snap)
        assert not sim.is_anim_playing
