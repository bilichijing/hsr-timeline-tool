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
from src.core.damage import DamageType
from src.core.simulator import BattleSimulator, EnemyState, PlayerAction
from src.core.skill import (
    ANIM_TIME_KEYS,
    ANIM_TIME_LABELS,
    DEFAULT_ANIM_TIMES,
    Skill,
    SkillEffect,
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
        assert window.defers_turn is True
        assert sim.anim_insertions == 0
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
        assert sim.anim_insertions == 1
        # 动画链：主行动 + 插入的终结技各一段（FIFO，外层先播）
        assert len(sim.anim_queue) == 2
        assert sim.anim_queue[0].defers_turn is True
        assert sim.anim_queue[1].skill_type == "ultra"
        # 插队不推进队列、不结束动画链
        assert sim.is_anim_playing

    def test_multiple_insertions_allowed(self):
        sim = self._ready_sim(energy=400.0)
        _act(sim)
        for _ in range(2):
            sim.characters[0].energy = 400.0
            assert sim.execute_ultra(0, target_id="enemy1") is not None
        assert sim.anim_insertions == 2
        # 主行动 + 两段终结技动画，按插入顺序排队
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "ultra", "ultra"]

    def test_ult_inserted_before_turn_end(self):
        """插入的终结技伤害排在主行动之后、回合结束（队列推进）之前。"""
        sim = self._ready_sim()
        _act(sim)
        actor_before = sim.action_queue.next_actor().unit_id
        sim.execute_ultra(0, target_id="enemy1")
        # 回合尚未结束：队列仍未推进（当前行动者还是自己）
        assert sim.action_queue.next_actor().unit_id == actor_before == "char1"
        # 主行动动画播完：只进入终结技动画段，回合仍未结束
        sim.finish_animation()
        assert sim.is_anim_playing
        assert sim.action_queue.next_actor().unit_id == "char1"
        # 整条动画链播完才推进队列
        sim.finish_animation()
        assert not sim.is_anim_playing
        assert sim.action_queue.next_actor().unit_id != "char1"

    def test_ult_outside_window_plays_own_animation(self):
        """没有主行动时（如 0 AV）插入终结技：开它自己的动画，不涉及回合结束。"""
        sim = self._ready_sim()
        log = sim.execute_ultra(0, target_id="enemy1")
        assert log is not None
        assert sim.is_anim_playing
        window = sim.anim_window
        assert window is not None
        assert window.skill_type == "ultra"
        assert window.defers_turn is False
        assert window.duration == pytest.approx(2.0)
        # 播完：没有回合可结束，回到待推进，AV 不变
        av_before = sim.total_av
        assert sim.tick_animation(2.1) is True
        assert not sim.is_anim_playing
        assert sim.total_av == pytest.approx(av_before)

    def test_ult_animation_queues_after_outer(self):
        """外层动画播完后才播终结技动画（FIFO）。"""
        sim = self._ready_sim()
        _act(sim)
        sim.execute_ultra(0, target_id="enemy1")
        outer = sim.anim_queue[0]
        assert outer.skill_type == "normal"
        # 外层还没播完：终结技动画在排队，队首仍是外层
        sim.tick_animation(0.5)
        assert sim.anim_window is outer
        assert len(sim.anim_queue) == 2
        # 外层播完 → 队首换成终结技动画
        sim.tick_animation(0.6)
        assert sim.is_anim_playing
        assert sim.anim_window is not None
        assert sim.anim_window.skill_type == "ultra"
        assert len(sim.anim_queue) == 1

    def test_insert_during_queued_ult_appends(self):
        """在排队的终结技动画期间再插入：追加到队尾。"""
        sim = self._ready_sim(energy=400.0)
        _act(sim)
        sim.execute_ultra(0, target_id="enemy1")
        # 播完外层，进入第一段终结技动画
        sim.tick_animation(1.1)
        assert sim.anim_window is not None and sim.anim_window.skill_type == "ultra"
        sim.characters[0].energy = 400.0
        assert sim.execute_ultra(0, target_id="enemy1") is not None
        assert [w.skill_type for w in sim.anim_queue] == ["ultra", "ultra"]
        assert sim.anim_insertions == 2


# ── 与一次性模拟 / 快照的交互 ────────────────────────────


class _FollowUpStub:
    """最小模块桩：在 on_skill_end 里追加一条追击 / 忆灵 / 秘技日志。"""

    def __init__(self, action_type: str = "follow_up") -> None:
        self.action_type = action_type
        self.calls = 0

    def on_skill_end(self, sim, char, skill, action, target, log) -> None:
        self.calls += 1
        sim.make_follow_up_log(char, target, notes="测试追加", action_type=self.action_type)


class _UltEnergyStub:
    """最小模块桩：终结技命中时给自己暂存能量（用于验证回能时机）。"""

    def __init__(self, amount: float = 99.0) -> None:
        self.amount = amount

    def on_attack_hit(
        self, sim, attacker, skill, target, effect, damage, log, action_token,
    ) -> None:
        if skill is not None and skill.skill_type == SkillType.ULTRA:
            sim.defer_energy(attacker, self.amount, log=log)


class _FollowUpEnergyStub:
    """最小模块桩：命中时给攻击者暂存指定能量（用于验证回能归属）。"""

    def __init__(self, amount: float) -> None:
        self.amount = amount

    def on_attack_hit(
        self, sim, attacker, skill, target, effect, damage, log, action_token,
    ) -> None:
        sim.defer_energy(attacker, self.amount, log=log)


class _FollowUpWithHitStub:
    """最小模块桩：终结技后追加一段带命中的追击，并给追击挂回能。"""

    def __init__(self, energy: float = 0.0) -> None:
        self.energy = energy

    def on_skill_end(self, sim, char, skill, action, target, log) -> None:
        if skill is None or skill.skill_type != SkillType.ULTRA or target is None:
            return
        fu_log = sim.make_follow_up_log(char, target, notes="测试追击")
        effect = SkillEffect(
            damage_type=DamageType.NORMAL,
            multiplier=1.0,
            toughness_damage=5,
            element=char.element,
        )
        sim.deal_damage(char, target, effect, skill_type=SkillType.FOLLOW_UP, log=fu_log)
        if self.energy:
            # 回能挂在"追击日志"上 → 应等追击动画开始才到账
            sim.defer_energy(char, self.energy, log=fu_log)


class TestExtraAnimations:
    """追击攻击 / 忆灵技 / 秘技也各占一段动画，排在本次技能动画之后。"""

    def _sim_with_stub(self, action_type: str = "follow_up", anim_times: dict | None = None):
        sim = _sim(anim_times=anim_times or {
            "normal": 1.0, "ultra": 2.0, "follow_up": 0.5, "memo_dnskill": 0.7,
        })
        stub = _FollowUpStub(action_type)
        sim.char_modules[sim.characters[0].unit_id] = stub
        return sim, stub

    def test_follow_up_queued_after_action(self):
        sim, stub = self._sim_with_stub()
        _act(sim)
        assert stub.calls == 1
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "follow_up"]
        segment = sim.anim_queue[1]
        assert segment.duration == pytest.approx(0.5)
        assert segment.skill_name == "追加攻击"
        assert segment.defers_turn is False

    def test_memo_skill_queued(self):
        sim, _ = self._sim_with_stub("memo_skill")
        _act(sim)
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "memo_dnskill"]
        assert sim.anim_queue[1].skill_name == "忆灵技"
        assert sim.anim_queue[1].duration == pytest.approx(0.7)

    def test_follow_up_defers_turn_when_main_has_no_anim(self):
        sim, _ = self._sim_with_stub(anim_times={"normal": 0.0, "follow_up": 0.5})
        _act(sim)
        # 主行动没动画，但追击有 → 仍需延迟回合结束
        assert sim.is_anim_playing
        assert [w.skill_type for w in sim.anim_queue] == ["follow_up"]
        assert sim.characters[0].buff_mgr.in_self_turn is True
        sim.finish_animation()
        assert not sim.is_anim_playing
        assert sim.characters[0].buff_mgr.in_self_turn is False

    def test_ult_follow_up_queued_after_ult(self):
        sim, _ = self._sim_with_stub()
        sim.characters[0].energy = 400.0
        sim.execute_ultra(0, target_id="enemy1")
        assert [w.skill_type for w in sim.anim_queue] == ["ultra", "follow_up"]

    def test_zero_duration_extra_is_skipped(self):
        sim, _ = self._sim_with_stub(anim_times={"normal": 1.0, "follow_up": 0.0})
        _act(sim)
        assert [w.skill_type for w in sim.anim_queue] == ["normal"]

    def test_step_drains_leftover_extra_anim(self):
        """兜底：结算外残留的追加段在 step() 开头被播完，不会卡住行动。"""
        sim, _ = self._sim_with_stub()
        _act(sim)
        sim.make_follow_up_log(sim.characters[0], sim.enemies[0])  # 结算外追加
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "follow_up"]
        # 直接 step：先播完旧链；残留追击段排在 char2 的行动动画之前，
        # char2 自己的追击段再排在它后面
        sim.step(PlayerAction(unit_id="char2", skill_type=SkillType.NORMAL, target_id="enemy1"))
        assert [w.unit_id for w in sim.anim_queue] == ["char1", "char2", "char2"]
        assert [w.skill_type for w in sim.anim_queue] == [
            "follow_up", "normal", "follow_up",
        ]


class TestDeferredEnergyAtChainStart:
    """延迟回能（defer_energy）在动画开始时（链就绪那一刻）发放。"""

    def test_energy_granted_when_animation_starts(self):
        sim = _sim(anim_times={"normal": 1.0})
        char = sim.characters[0]
        before = char.energy
        _act(sim)                               # 普攻：动画开始 → 技能回能立即到账
        assert sim.is_anim_playing
        assert char.energy == pytest.approx(before + 20)   # 技能自身回能 20
        assert not sim._pending_energy
        # 播放过程中不再变化
        sim.tick_animation(0.4)
        sim.tick_animation(0.2)
        assert char.energy == pytest.approx(before + 20)
        sim.tick_animation(0.5)
        assert not sim.is_anim_playing
        assert char.energy == pytest.approx(before + 20)

    def test_extra_defer_during_chain_lands_at_chain_end(self):
        """动画已在播时再 defer（模块中途加的能量）：链尾兜底发放。"""
        sim = _sim(anim_times={"normal": 1.0, "follow_up": 1.0})
        stub = _FollowUpStub()
        sim.char_modules[sim.characters[0].unit_id] = stub
        char = sim.characters[0]
        before = char.energy
        _act(sim)
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "follow_up"]
        after_act = char.energy
        assert after_act == pytest.approx(before + 20)
        sim.defer_energy(char, 7.0)             # 链已开始：等链尾
        sim.tick_animation(0.9)                 # normal 还剩 0.1
        assert char.energy == pytest.approx(after_act)
        sim.tick_animation(0.2)                 # normal 播完，进入 follow_up
        assert char.energy == pytest.approx(after_act)
        sim.tick_animation(1.1)                 # 整条链播完
        assert not sim.is_anim_playing
        assert char.energy == pytest.approx(after_act + 7.0)

    def test_energy_released_on_chain_end_if_skipped(self):
        """手动跳过动画（finish_all_animations）时，中途暂存的能量在链尾兜底发放。"""
        sim = _sim(anim_times={"normal": 1.0})
        char = sim.characters[0]
        _act(sim)
        after_act = char.energy
        sim.defer_energy(char, 3.0)
        sim.finish_all_animations()
        assert char.energy == pytest.approx(after_act + 3.0)


    def test_inserted_ult_energy_waits_for_its_own_animation(self):
        """前一段动画还在播时插队终结技：能量等它的动画开始才到账。"""
        sim = _sim(anim_times={"normal": 1.0, "ultra": 1.0})
        caster = sim.characters[1]
        stub = _UltEnergyStub()
        sim.char_modules[caster.unit_id] = stub
        _act(sim, SkillType.NORMAL)              # 甲普攻，动画 1.0s 开始
        assert [w.skill_type for w in sim.anim_queue] == ["normal"]
        caster.energy = caster.base_stats.energy_max
        sim.execute_ultra(1)                     # 乙插队终结技（动画排在普攻后）
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "ultra"]
        after_cast = caster.energy               # 已扣终结技耗能，回能未到账
        assert after_cast == pytest.approx(0.0)
        # 普攻播完 → 终结技动画开始 → 此时才到账
        sim.tick_animation(1.1)
        assert sim.is_anim_playing
        assert sim.anim_window.skill_type == "ultra"
        assert caster.energy == pytest.approx(after_cast + 99.0)


    def test_follow_up_energy_waits_for_follow_up_animation(self):
        """终结技 + 追击链：追击段的回能要等追击动画开始才到账。"""
        sim = _sim(anim_times={"normal": 1.0, "ultra": 1.0, "follow_up": 1.0})
        caster = sim.characters[1]
        sim.char_modules["stub_ult"] = _UltEnergyStub(30.0)
        _act(sim, SkillType.NORMAL)
        assert [w.skill_type for w in sim.anim_queue] == ["normal"]
        # 此时才装"终结技后追加追击（带 20 回能）"的桩：只给终结技加追击段
        sim.char_modules["stub_fu"] = _FollowUpWithHitStub(energy=20.0)
        caster.energy = caster.base_stats.energy_max
        sim.execute_ultra(1)
        assert [w.skill_type for w in sim.anim_queue] == ["normal", "ultra", "follow_up"]
        assert caster.energy == pytest.approx(0.0)             # 扣耗能后
        sim.tick_animation(1.1)                                # 普攻播完 → 终结技开播
        assert sim.anim_window.skill_type == "ultra"
        assert caster.energy == pytest.approx(30.0)            # 只有终结技段
        sim.tick_animation(1.1)                                # 终结技播完 → 追击开播
        assert sim.anim_window.skill_type == "follow_up"
        assert caster.energy == pytest.approx(30.0 + 20.0)     # 追击段到账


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
