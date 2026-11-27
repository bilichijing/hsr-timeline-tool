"""风堇（char_id=1409）技能与轻量忆灵小伊卡测试。"""

from __future__ import annotations

import pytest

from src.core.buff import Buff, BuffDuration
from src.core.character_factory import build_character_unit
from src.core.characters import HyacineModule, get_module_cls
from src.core.characters.hyacine import (
    AUTO_HEAL_PCT,
    E2_SPD_BUFF_ID,
    E4_CRIT_BUFF_ID,
    E6_RES_PEN_BUFF_ID,
)
from src.core.simulator import ActionLog, BattleSimulator, CharacterUnit, EnemyState, PlayerAction
from src.core.skill import SkillEffect, SkillType, parse_all_skills
from src.core.stats import BaseStats, StatBonus


def _lv(params, count=15):
    return {str(i + 1): {"param_list": list(params)} for i in range(count)}


def _skills_raw() -> dict:
    return {
        "140901": {
            "id": 140901, "name": "普攻", "type": "Normal", "type_name": "普攻",
            "sp_base": 20, "bp_need": -1, "bp_add": 1,
            "show_stance_list": [30, 0, 0], "level": _lv([0.25], 10),
        },
        "140902": {
            "id": 140902, "name": "战技", "type": "BPSkill", "type_name": "战技",
            "sp_base": 30, "bp_need": 1,
            "show_stance_list": [0, 0, 0],
            "level": _lv([0.04, 40, 0.05, 50]),
        },
        "140903": {
            "id": 140903, "name": "终结技", "type": "Ultra", "type_name": "终结技",
            "sp_base": 5, "bp_need": -1,
            "show_stance_list": [0, 0, 0],
            "level": _lv([0.05, 50, 0.15, 150, 3, 0.06, 60]),
        },
        "140904": {
            "id": 140904, "name": "天赋", "type": None, "type_name": "天赋",
            "sp_base": None, "bp_need": -1,
            "level": _lv([0.5, 1, 0.4, 2, 3]),
        },
        "140907": {
            "id": 140907, "name": "秘技", "type": "Maze", "type_name": "秘技",
            "level": {"1": {"param_list": [0.3, 600, 0.2, 2]}},
        },
    }


def _memosprite_raw() -> dict:
    return {
        "skills": {
            "1140901": {
                "name": "乌云乌云快走开！", "type": "Servant", "type_name": "忆灵技",
                "level": _lv([0.1, 0.5], 10),
            },
            "1140903": {
                "name": "牵起晴空的手", "type": None, "type_name": "忆灵天赋",
                "level": {"1": {"param_list": [0.04, 0.01, 10, 0.01, 10]}},
            },
            "1140905": {
                "name": "展翼，奔向日辉", "type": None, "type_name": "忆灵天赋",
                "level": {"1": {"param_list": [15, 30]}},
            },
        }
    }


def _make_hyacine(outgoing_heal: float = 0.0) -> CharacterUnit:
    char = CharacterUnit(
        unit_id="hyacine", name="风堇", path="Memory", element="Wind", level=80,
        char_id="1409",
    )
    char.base_stats = BaseStats(
        hp_base=10000, atk_base=1000, spd_base=100, energy_max=140,
        outgoing_heal=outgoing_heal, crit_rate=0.0,
    )
    char.bonus_stats = StatBonus()
    char.skills = parse_all_skills(_skills_raw(), level=1, ultra_energy_cost=140)
    char.memosprite_raw = _memosprite_raw()
    char.memo_skill_level = 1
    return char


def _make_sim(char: CharacterUnit) -> BattleSimulator:
    enemy = EnemyState(
        unit_id="e1", name="木桩",
        max_hp=100000, current_hp=100000,
        max_toughness=100, current_toughness=100,
        weakness_elements=["Wind"], speed=0,
    )
    sim = BattleSimulator(characters=[char], enemies=[enemy])
    sim.setup()
    return sim


def _module(sim: BattleSimulator) -> HyacineModule:
    return sim.char_modules["hyacine"]


# 风堇 1409 星魂（nanoka 原始 ranks 结构，params 为 param_list）
HYACINE_RANKS = {
    "1": {
        "id": 140901, "name": "呵护黑夜中的烛火",
        "desc": "风堇处于【雨过天晴】状态时，我方全体目标生命上限额外提高<unbreak>#1[i]%</unbreak>，"
                "并且施放攻击后立即回复等同于风堇<unbreak>#2[i]%</unbreak>生命上限的生命值。",
        "param_list": [0.5, 0.08],
    },
    "2": {
        "id": 140902, "name": "请来我的庭院坐坐",
        "desc": "我方目标生命值降低时，速度提高<unbreak>#1[i]%</unbreak>，"
                "持续<unbreak>#2[i]</unbreak>回合。",
        "param_list": [0.3, 2],
    },
    "3": {
        "id": 140903, "name": "出发！向阳的历险",
        "desc": "终结技等级+2，最多不超过<unbreak>15</unbreak>级；"
                "普攻等级+1，最多不超过<unbreak>10</unbreak>级；"
                "忆灵技等级+1，最多不超过<unbreak>10</unbreak>级。",
        "param_list": [],
    },
    "4": {
        "id": 140904, "name": "送你一颗橙晖琥珀",
        "desc": "行迹【暴风停歇】获得强化，每超过<unbreak>#1[i]</unbreak>点速度，"
                "风堇和小伊卡的暴击伤害额外提高<unbreak>#2[i]%</unbreak>。",
        "param_list": [1, 0.02],
    },
    "5": {
        "id": 140905, "name": "红霞映入海的背面",
        "desc": "战技等级+2，最多不超过<unbreak>15</unbreak>级；"
                "天赋等级+2，最多不超过<unbreak>15</unbreak>级；"
                "忆灵天赋等级+1，最多不超过<unbreak>10</unbreak>级。",
        "param_list": [],
    },
    "6": {
        "id": 140906, "name": "天空…应我的祈愿",
        "desc": "小伊卡施放忆灵技清空累计治疗数值改为<unbreak>#1[i]%</unbreak>，"
                "小伊卡在场时，我方全体目标的全属性抗性穿透提高<unbreak>#2[i]%</unbreak>。",
        "param_list": [0.12, 0.2],
    },
}

# build_character_unit 用的最小 80 级面板（只验证忆灵技等级叠加，不校验具体数值）
STATS80 = {
    "hp_base": 1000, "hp_add": 10,
    "attack_base": 100, "attack_add": 1,
    "defence_base": 100, "defence_add": 1,
    "speed_base": 100,
}


class TestRegistration:
    def test_registered(self):
        assert get_module_cls("1409") is HyacineModule


class TestHealing:
    def test_outgoing_and_incoming_additive(self):
        char = _make_hyacine(outgoing_heal=0.2)
        ally = CharacterUnit(unit_id="ally", name="队友", path="Rogue", element="Thunder", level=80)
        ally.base_stats = BaseStats(hp_base=5000, spd_base=90, energy_max=100, incoming_heal=0.5)
        enemy = EnemyState(
            unit_id="e1", name="木桩", max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100, weakness_elements=["Wind"], speed=0,
        )
        sim = BattleSimulator(characters=[char, ally], enemies=[enemy])
        sim.setup()
        ally.current_hp = 1000
        actual, raw = sim.heal(char, ally, 100)
        # (1 + 0.2 + 0.5) = 1.7，加算
        assert raw == pytest.approx(170)
        assert actual == pytest.approx(170)
        assert ally.current_hp == pytest.approx(1170)


class TestHyacineSkills:
    def test_skill_summons_and_heals(self):
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        char.current_hp = 5000
        sim.step(PlayerAction(unit_id="hyacine", skill_type=SkillType.SKILL, target_id="e1"))
        assert module.memosprite_alive
        assert module.memosprite_max_hp == pytest.approx(12000 * 0.5)
        assert char.current_hp == pytest.approx(5000 + 0.04 * 12000 + 40)
        assert module.cumulative_healing > 0

    def test_ultra_sunny_max_hp_and_memo_turn(self):
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        sim.step(PlayerAction(unit_id="hyacine", skill_type=SkillType.SKILL, target_id="e1"))
        char.current_hp = 3000
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        assert module.sunny_turns == 3
        # 终结技先治疗 550，随后生命上限提高并保持治疗后的血量比例
        base_after_tech = 10000 * 1.2
        after_heal = 3000 + (0.05 * base_after_tech + 50)
        new_max = 10000 * (1 + 0.2 + 0.15) + 150
        assert char.final_stats().hp == pytest.approx(new_max)
        assert char.current_hp == pytest.approx(new_max * (after_heal / base_after_tech))
        # 终结技后小伊卡额外回合自动忆灵技
        memo_logs = [l for l in sim.logs if l.action_type == "memo_skill"]
        assert memo_logs

    def test_orb_badge_tracks_sunny_turns(self):
        """头像徽章：大招 buff【雨过天晴】剩余回合（绿），未生效时返回 None。"""
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        assert module.BADGE_COLOR == "#5FC97E"
        assert module.orb_badge(sim) is None       # 未放大招不显示
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        assert module.sunny_limit == 3
        assert module.orb_badge(sim) == (3, 3)
        # 回合开始 -1
        sim.step(PlayerAction(unit_id="hyacine", skill_type=SkillType.NORMAL, target_id="e1"))
        assert module.orb_badge(sim) == (2, 3)
        # buff 到期后隐藏
        module.sunny_turns = 0
        assert module.orb_badge(sim) is None

    def test_memo_skill_is_separate_action(self):
        """忆灵技是独立攻击行动：开启新行动令牌。

        这样按"行动"计的效果（缇宝 A4 回能、不死途天赋、千冶充能）不会与
        风堇本体行动去重——本体普攻后忆灵技仍能各自触发一次。
        """
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        module._summon_memosprite(sim, char)
        token_before = sim.action_token
        module._execute_memo_skill(sim, char)
        assert sim.action_token == token_before + 1

    def test_auto_heal_once_per_detection_and_sunny_extra(self):
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        # 手动召唤小伊卡
        module._summon_memosprite(sim, char)
        module._update_hp_snapshot(sim)
        char.current_hp -= 1000
        module._check_auto_heal(sim)
        expected_cost = module.memosprite_max_hp * 0.04
        assert module.memosprite_hp == pytest.approx(module.memosprite_max_hp - expected_cost)
        assert char.current_hp > 9000  # 已回复
        module.sunny_turns = 1
        hp_before_extra = char.current_hp
        char.current_hp -= 1000
        module._check_auto_heal(sim)
        # 非晴天仍按一个目标治疗；晴天额外回复一次
        assert char.current_hp > hp_before_extra - 1000

    def test_memo_dies_and_leaves(self):
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        module._summon_memosprite(sim, char)
        module._update_hp_snapshot(sim)
        module.memosprite_hp = 1
        char.current_hp -= 1000
        module._check_auto_heal(sim)
        assert not module.memosprite_alive
        assert module.memosprite_hp == 0


class TestTechniqueBuffExpiry:
    def test_tech_hp_buff_expiry_preserves_ratio(self):
        """秘技生命上限 2 回合后消失，当前生命按剩余比例同步降低。"""
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        assert char.final_stats().hp == pytest.approx(12000)
        char.current_hp = 6000  # 50%
        module.on_turn_start(sim, char)
        module.on_turn_start(sim, char)
        assert char.final_stats().hp == pytest.approx(10000)
        assert char.current_hp == pytest.approx(5000)


class TestBattleStartAV:
    def test_hyacine_first_av_uses_final_speed(self):
        """风堇第一动行动值应按进战最终速度计算（10000/260≈38.46）。"""
        char = _make_hyacine()
        char.base_stats.spd_base = 110
        # 光锥第一句速度 18% 与遗器 125/320 各 +6% 都已计入局外面板绿字
        char.bonus_stats = StatBonus(spd_pct=0.30, spd_flat=117.0)
        char.lightcone_id = "23042"
        char.lightcone_rank = 1
        char.lightcone_params = [0.18, 0.01, 0, 0.18, 2, 2.5]
        char.relic_set_counts = {"125": 4, "320": 2}
        char.relic_set_effects = {
            "125": {"2": [0.06], "4": [0.06, 0.15, 2]},
            "320": {"2": [0.06, 135, 180, 0.12, 0.2]},
        }
        sim = _make_sim(char)
        assert char.final_stats().spd == pytest.approx(260)
        actor = sim.action_queue.next_actor()
        assert actor.unit_id == "hyacine"
        assert actor.speed == pytest.approx(260)
        assert actor.current_av == pytest.approx(10000 / 260)


class TestSunnyAtCastTime:
    """【雨过天晴】在施放终结技时立刻生效（而不是行动结束才生效）。"""

    def _sim(self):
        char = _make_hyacine()
        ally = CharacterUnit(unit_id="ally", name="队友", path="Rogue", element="Thunder", level=80)
        ally.base_stats = BaseStats(hp_base=5000, spd_base=90, energy_max=100)
        ally.bonus_stats = StatBonus()
        enemy = EnemyState(
            unit_id="e1", name="木桩", max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100, weakness_elements=["Wind"], speed=0,
        )
        sim = BattleSimulator(characters=[char, ally], enemies=[enemy])
        sim.setup()
        return sim, char, ally

    def test_sunny_visible_to_other_modules_skill_end(self):
        """其他角色 on_skill_end（如缇宝天赋追击）能看到雨过天晴提高后的生命上限。"""
        sim, char, ally = self._sim()
        hp_before = ally.final_stats().hp
        seen: dict[str, float] = {}

        class _Probe:
            def on_skill_end(self, sim_, char_, skill, action, target, log):
                seen.update({c.unit_id: c.final_stats().hp for c in sim_.characters})

        sim.char_modules["probe"] = _Probe()
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        module = _module(sim)
        assert module.sunny_turns == 3
        # 终结技 #3 = 0.15、#4 = 150：我方全体生命上限提高
        # 基础生命 5000 + 秘技 20% + 雨过天晴 15% / 150 = 5000×1.35 + 150
        expected_hp = 5000 * (1 + 0.20 + 0.15) + 150
        assert seen["ally"] == pytest.approx(expected_hp)
        assert ally.final_stats().hp == pytest.approx(expected_hp)
        assert hp_before > 0

    def test_heal_before_buff_order(self):
        """先治疗、后上【雨过天晴】（与技能描述顺序一致）。"""
        sim, char, ally = self._sim()
        module = _module(sim)
        calls: list[str] = []
        orig_heal = module._heal_ally
        orig_memo_heal = module._heal_memosprite
        orig_sunny = module._apply_sunny_buffs

        def heal_spy(*args, **kwargs):
            calls.append("heal")
            return orig_heal(*args, **kwargs)

        def memo_heal_spy(*args, **kwargs):
            calls.append("memo_heal")
            return orig_memo_heal(*args, **kwargs)

        def sunny_spy(*args, **kwargs):
            calls.append("sunny")
            return orig_sunny(*args, **kwargs)

        module._heal_ally = heal_spy
        module._heal_memosprite = memo_heal_spy
        module._apply_sunny_buffs = sunny_spy
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        assert calls == ["heal", "heal", "memo_heal", "sunny"]


class TestMemospriteLightconeInteraction:
    """忆灵技与光锥 23042 的相互作用：易伤时序与忆灵面板。"""

    def _sim_with_lc(self):
        char = _make_hyacine()
        char.lightcone_id = "23042"
        char.lightcone_rank = 1
        char.lightcone_params = [0.18, 0.01, 0.0, 0.18, 2, 2.5]
        sim = _make_sim(char)
        module = _module(sim)
        module._summon_memosprite(sim, char)
        module.cumulative_healing = 1000.0
        return sim, char, module

    def test_memo_skill_gets_vulnerability(self):
        """忆灵技【施放时】就施加光锥易伤：本体与附加伤害都吃到。"""
        sim, char, module = self._sim_with_lc()
        lc = sim.lightcone_modules["hyacine"]
        lc.consumed_total = 100.0          # 模拟此前施放技能消耗的生命值
        module.memo_dmg_bonus = 0.4
        module._execute_memo_skill(sim, char)
        log = next(l for l in sim.logs if l.action_type == "memo_skill")
        assert len(log.damage_records) == 2
        for record in log.damage_records:
            assert record.breakdown.vuln_zone == pytest.approx(1.18)
        # 光锥附加伤害按忆灵面板结算：增伤区包含忆灵天赋增伤
        extra = log.damage_records[-1]
        base_dmg_bonus = char.final_stats().dmg_bonus
        assert extra.breakdown.dmg_zone == pytest.approx(1 + base_dmg_bonus + 0.4)

    def test_memosprite_panel(self):
        """忆灵面板：未召唤返回 None，召唤后带生命 / 增伤 / 忆灵技基础值。"""
        char = _make_hyacine()
        sim = _make_sim(char)
        module = _module(sim)
        assert module.memosprite_panel(sim) is None
        module._summon_memosprite(sim, char)
        module.cumulative_healing = 500.0
        panel = module.memosprite_panel(sim)
        assert panel is not None
        assert panel["name"] == "小伊卡"
        assert panel["max_hp"] == pytest.approx(module.memosprite_max_hp)
        assert panel["skill_base"] == pytest.approx(500.0 * 0.10)


class TestCloudTrace:
    """额外能力【阴云莞尔】：风堇与小伊卡暴击率 +100%，低血治疗 +25%。"""

    def _make_with_trace(self, outgoing_heal: float = 0.0) -> CharacterUnit:
        char = _make_hyacine(outgoing_heal=outgoing_heal)
        char.skill_trees_raw = {
            "group": {
                "point": {
                    "point_type": 3,
                    "point_name": "阴云莞尔",
                    "param_list": [1, 0.5, 0.25],
                },
            },
        }
        return char

    def test_crit_rate_applies_to_owner_and_memosprite(self):
        char = self._make_with_trace()
        sim = _make_sim(char)
        module = _module(sim)
        assert char.final_stats().crit_rate == pytest.approx(0.0 + 1.0)
        module._summon_memosprite(sim, char)
        stats = module.memosprite_stats(sim)
        assert stats is not None
        assert stats.crit_rate == pytest.approx(1.0)
        assert module.memosprite_panel(sim)["crit_rate"] == pytest.approx(1.0)

    def test_low_hp_heal_bonus(self):
        char = self._make_with_trace()
        sim = _make_sim(char)
        module = _module(sim)
        max_hp = char.final_stats().hp
        char.current_hp = max_hp * 0.4        # ≤ 50% → 治疗 ×1.25
        before = char.current_hp
        module._heal_ally(sim, char, char, 100.0)
        assert char.current_hp - before == pytest.approx(125.0)
        char.current_hp = max_hp * 0.8        # > 50% → 无加成
        before = char.current_hp
        module._heal_ally(sim, char, char, 100.0)
        assert char.current_hp - before == pytest.approx(100.0)

    def test_low_hp_heal_bonus_additive_with_outgoing(self):
        """阴云莞尔 +25% 与面板治疗量加成同乘区加算：100 ×(1+0.2+0.25)，不是 1.2×1.25。"""
        char = self._make_with_trace(outgoing_heal=0.2)
        sim = _make_sim(char)
        module = _module(sim)
        max_hp = char.final_stats().hp
        char.current_hp = max_hp * 0.4
        before = char.current_hp
        module._heal_ally(sim, char, char, 100.0)
        assert char.current_hp - before == pytest.approx(145.0)


class TestStormTrace:
    """额外能力【暴风停歇】：速度 > 200 时生命上限 +20%，超速提高治疗量。"""

    PARAMS = [200, 0.2, 1, 0.01, 200]

    def _make_with_trace(self, spd_flat: float, outgoing_heal: float = 0.0) -> CharacterUnit:
        char = _make_hyacine(outgoing_heal=outgoing_heal)
        char.bonus_stats = StatBonus(spd_flat=spd_flat)
        char.skill_trees_raw = {
            "group": {
                "point": {
                    "point_type": 3,
                    "point_name": "暴风停歇",
                    "param_list": list(self.PARAMS),
                },
            },
        }
        return char

    def test_hp_buff_and_memo_inherit(self):
        """速度 260 → 生命上限 10000×(1+秘技20%+暴风20%)；小伊卡继承 50%。"""
        char = self._make_with_trace(160)
        sim = _make_sim(char)
        module = _module(sim)
        assert char.final_stats().spd == pytest.approx(260)
        assert char.final_stats().hp == pytest.approx(10000 * 1.4)
        module._summon_memosprite(sim, char)
        assert module.memosprite_max_hp == pytest.approx(10000 * 1.4 * 0.5)

    def test_no_buff_below_threshold(self):
        """速度 100 → 只吃秘技 20%，无暴风加成。"""
        char = self._make_with_trace(0)
        sim = _make_sim(char)
        assert char.final_stats().hp == pytest.approx(10000 * 1.2)

    def test_heal_bonus_per_excess_speed(self):
        """超出 60 点速度 → 治疗量 ×(1+60%)；未达阈值无加成。"""
        char = self._make_with_trace(160)
        sim = _make_sim(char)
        module = _module(sim)
        max_hp = char.final_stats().hp
        char.current_hp = max_hp * 0.8       # > 50%：不吃阴云莞尔
        before = char.current_hp
        module._heal_ally(sim, char, char, 100.0)
        assert char.current_hp - before == pytest.approx(160.0)

        slow = self._make_with_trace(0)
        slow_sim = _make_sim(slow)
        slow_module = _module(slow_sim)
        slow_max = slow.final_stats().hp
        slow.current_hp = slow_max * 0.8
        before_slow = slow.current_hp
        slow_module._heal_ally(slow_sim, slow, slow, 100.0)
        assert slow.current_hp - before_slow == pytest.approx(100.0)

    def test_heal_bonus_counts_whole_points_only(self):
        """266.6 速 → 超出 66.6 点只计 66 整点：+66%（不是 66.6%）."""
        char = self._make_with_trace(166.6)
        sim = _make_sim(char)
        module = _module(sim)
        assert char.final_stats().spd == pytest.approx(266.6)
        assert module._storm_heal_bonus(char) == pytest.approx(0.66)
        assert module.heal_bonus_extra(sim) == pytest.approx(0.66)
        char.current_hp = char.final_stats().hp * 0.8       # > 50%：不吃阴云莞尔
        before = char.current_hp
        module._heal_ally(sim, char, char, 100.0)
        assert char.current_hp - before == pytest.approx(166.0)

    def test_storm_hp_buff_only_on_hyacine(self):
        """暴风停歇的生命上限加成只作用于风堇自己（小伊卡按 50% 继承）。"""
        char = self._make_with_trace(160)
        ally = CharacterUnit(unit_id="ally", name="队友", path="Rogue", element="Thunder", level=80)
        ally.base_stats = BaseStats(hp_base=5000, spd_base=90, energy_max=100)
        ally.bonus_stats = StatBonus()
        enemy = EnemyState(
            unit_id="e1", name="木桩", max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100, weakness_elements=["Wind"], speed=0,
        )
        sim = BattleSimulator(characters=[char, ally], enemies=[enemy])
        sim.setup()
        ally_hp_buffs = [b for b in ally.buff_mgr.buffs if "暴风停歇" in b.name]
        assert not ally_hp_buffs
        owner_buffs = [b for b in char.buff_mgr.buffs if "暴风停歇" in b.name]
        assert len(owner_buffs) == 1
        assert char.final_stats().hp == pytest.approx(10000 * 1.4)
        # 队友只吃秘技的 +20%（5000×1.2），没有暴风停歇加成
        assert ally.final_stats().hp == pytest.approx(5000 * 1.2)
        assert [b for b in ally.buff_mgr.buffs if "暴风停歇" not in b.name]

    def test_technique_heal_uses_storm_bonus(self):
        """行迹在秘技之前读取：秘技治疗按"含暴风 +20%"的面板 ×(1+60%) 计算（秘技自身的 +20% 仍在其后施加）。"""
        char = self._make_with_trace(160)
        sim = _make_sim(char)
        module = _module(sim)
        # 施放瞬间面板 = 10000×(1+暴风20%) = 12000；再吃 +60% 治疗加成
        expected = (12000.0 * 0.3 + 600.0) * (1.0 + 0.6)
        assert module.cumulative_healing == pytest.approx(expected)

    def test_heal_bonus_additive_with_outgoing_heal(self):
        """暴风治疗加成与面板治疗量加成同乘区加算：(1 + 0.5 + 2.0)，不是 2.5×3。"""
        char = self._make_with_trace(400, outgoing_heal=0.5)   # 速度 500 → 超出 300 封顶 200 → +200%
        sim = _make_sim(char)
        module = _module(sim)
        assert module._storm_heal_bonus(char) == pytest.approx(2.0)
        char.current_hp = char.final_stats().hp * 0.8          # > 50%：不吃阴云莞尔
        before = char.current_hp
        module._heal_ally(sim, char, char, 100.0)
        assert char.current_hp - before == pytest.approx(350.0)

    def test_storm_hp_syncs_on_action_end(self):
        """战斗中提速跨越阈值后，行动结束即同步生命上限（不必等下一个自身回合）。"""
        char = self._make_with_trace(0)                        # 初始 100 速：未激活
        sim = _make_sim(char)
        module = _module(sim)
        module._summon_memosprite(sim, char)
        assert char.final_stats().hp == pytest.approx(10000 * 1.2)
        sim.characters[0].buff_mgr.add(Buff(
            id="test_spd", name="test_spd", stat="spd_flat", value=160,
            duration_type=BuffDuration.PERMANENT, duration_count=-1,
            source_unit="test",
        ))
        assert char.final_stats().spd == pytest.approx(260)
        assert char.final_stats().hp == pytest.approx(10000 * 1.2)   # 尚未同步
        module.on_post_skill(
            sim, char, char.skills["140901"],
            PlayerAction(unit_id="hyacine", skill_type=SkillType.NORMAL),
            None,
            ActionLog(av=0, total_av=0, actor_id="hyacine", actor_name="风堇",
                      action_type="normal"),
        )
        assert char.final_stats().hp == pytest.approx(10000 * 1.4)
        assert module.memosprite_max_hp == pytest.approx(10000 * 1.4 * 0.5)

    def test_panel_heal_bonus_extra_reports_storm(self):
        """UI 面板「治疗量加成」的额外值：260 速 → +60%；未达阈值 → 0。"""
        char = self._make_with_trace(160)
        sim = _make_sim(char)
        assert _module(sim).heal_bonus_extra(sim) == pytest.approx(0.6)
        slow = self._make_with_trace(0)
        slow_sim = _make_sim(slow)
        assert _module(slow_sim).heal_bonus_extra(slow_sim) == pytest.approx(0.0)


class TestEidolons:
    """风堇星魂 E1~E6（参数经 get_rank_param 读取，rank >= N 生效）。"""

    @staticmethod
    def _storm_trace() -> dict:
        """【暴风停歇】额外能力（与 TestStormTrace.PARAMS 一致）。"""
        return {
            "group": {
                "point": {
                    "point_type": 3,
                    "point_name": "暴风停歇",
                    "param_list": [200, 0.2, 1, 0.01, 200],
                },
            },
        }

    def _with_ranks(self, rank: int, **kwargs) -> CharacterUnit:
        char = _make_hyacine(**kwargs)
        char.rank = rank
        char.ranks_raw = HYACINE_RANKS
        return char

    def _sim_with_ranks(self, rank: int, **kwargs):
        char = self._with_ranks(rank, **kwargs)
        sim = _make_sim(char)
        return sim, char, _module(sim)

    def _team_sim(self, rank: int):
        """风堇 + 一名队友（5000 生命）的模拟。"""
        char = self._with_ranks(rank)
        ally = CharacterUnit(unit_id="ally", name="队友", path="Rogue", element="Thunder", level=80)
        ally.base_stats = BaseStats(hp_base=5000, spd_base=90, energy_max=100)
        ally.bonus_stats = StatBonus()
        enemy = EnemyState(
            unit_id="e1", name="木桩", max_hp=100000, current_hp=100000,
            max_toughness=100, current_toughness=100, weakness_elements=["Wind"], speed=0,
        )
        sim = BattleSimulator(characters=[char, ally], enemies=[enemy])
        sim.setup()
        return sim, char, ally

    # ── E1 呵护黑夜中的烛火 ───────────────────────────
    def test_e1_sunny_max_hp_extra_for_all_allies(self):
        """E1：雨过天晴生命上限额外 +50%（与 +15% 同乘区加算，全队生效）。"""
        sim, char, ally = self._team_sim(1)
        module = _module(sim)
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        assert module.e1_hp_pct == pytest.approx(0.5)
        # 我方全体：基础 ×(1 + 秘技20% + 雨过天晴15% + 星魂50%) + 固定150
        assert char.final_stats().hp == pytest.approx(10000 * (1 + 0.20 + 0.15 + 0.50) + 150)
        assert ally.final_stats().hp == pytest.approx(5000 * (1 + 0.20 + 0.15 + 0.50) + 150)
        # 小伊卡生命上限按风堇最终生命上限的 50% 继承（含星魂加成）
        assert module.memosprite_max_hp == pytest.approx(char.final_stats().hp * 0.5)
        # 雨过天晴结束后，星魂的额外 +50% 一并移除
        module._remove_sunny_buffs(sim)
        assert char.final_stats().hp == pytest.approx(10000 * 1.2)
        assert ally.final_stats().hp == pytest.approx(5000 * 1.2)

    def test_e1_attack_heal_once_per_action(self):
        """E1：攻击后回复风堇 8% 生命上限；同一行动令牌的多段命中只回一次。"""
        sim, char, module = self._sim_with_ranks(1)
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        # 关掉小伊卡：避免忆灵技这次独立行动在断言前插入额外治疗
        module.memosprite_alive = False
        max_hp = char.final_stats().hp
        char.current_hp = max_hp * 0.5
        log = ActionLog(
            av=0, total_av=0, actor_id="hyacine", actor_name="风堇", action_type="normal",
        )
        before = char.current_hp
        effect = SkillEffect()
        for _ in range(3):   # 同一次行动的三段命中
            module.on_attack_hit(sim, char, None, sim.enemies[0], effect, 100.0, log, 777)
        assert char.current_hp - before == pytest.approx(max_hp * 0.08)
        assert "星魂1" in log.notes
        # 新的行动令牌 → 再回复一次
        module.on_attack_hit(sim, char, None, sim.enemies[0], effect, 100.0, log, 778)
        assert char.current_hp - before == pytest.approx(max_hp * 0.16)

    # ── E2 请来我的庭院坐坐 ───────────────────────────
    def test_e2_speed_buff_on_hp_drop(self):
        """E2：生命值降低 → 速度 +30% 持续 2 回合，同名不叠加。"""
        sim, char, module = self._sim_with_ranks(2)
        assert char.final_stats().spd == pytest.approx(100.0)
        char.current_hp -= 1000
        module._check_auto_heal(sim)
        buffs = [b for b in char.buff_mgr.buffs if b.id == E2_SPD_BUFF_ID]
        assert len(buffs) == 1
        assert buffs[0].stat == "spd_pct"
        assert buffs[0].value == pytest.approx(0.30)
        assert buffs[0].duration_type is BuffDuration.TURNS_SELF_END
        assert buffs[0].duration_count == 2
        assert char.final_stats().spd == pytest.approx(130.0)
        # 再次降低只刷新剩余回合，不叠层
        char.current_hp -= 100
        module._check_auto_heal(sim)
        assert len([b for b in char.buff_mgr.buffs if b.id == E2_SPD_BUFF_ID]) == 1
        # 2 个自身回合结束后过期
        for _ in range(2):
            char.buff_mgr.begin_turn()
            char.buff_mgr.tick_turn_end()
            char.buff_mgr.end_turn()
        assert not [b for b in char.buff_mgr.buffs if b.id == E2_SPD_BUFF_ID]
        assert char.final_stats().spd == pytest.approx(100.0)

    def test_e2_ignores_max_hp_buff_changes(self):
        """E2 只看生命值比例：生命上限 buff 生效/到期不算"生命值降低"。"""
        sim, char, module = self._sim_with_ranks(2)
        char.energy = 140
        sim.execute_ultra(0, target_id="e1")
        module.memosprite_alive = False      # 避免忆灵技插入额外治疗
        assert not [b for b in char.buff_mgr.buffs if b.id == E2_SPD_BUFF_ID]
        # 雨过天晴到期：上限下降、当前生命按比例同步下降，但比例未降低 → 不触发
        module._remove_sunny_buffs(sim)
        module._update_hp_snapshot(sim)
        assert not [b for b in char.buff_mgr.buffs if b.id == E2_SPD_BUFF_ID]
        # 真正的生命值降低（比例下降）才触发
        char.current_hp -= 500
        module._update_hp_snapshot(sim)
        assert [b for b in char.buff_mgr.buffs if b.id == E2_SPD_BUFF_ID]

    # ── E3 出发！向阳的历险 ───────────────────────────
    def test_e3_memo_skill_level_from_ranks(self):
        """E3：忆灵技等级 +1 由 character_factory 叠加到 memo_skill_level。"""
        char = build_character_unit(
            unit_id="hyacine", name="风堇", path="Memory", element="Wind",
            stats80=STATS80, skills_raw=_skills_raw(), sp_need=140,
            rank=3, ranks_raw=HYACINE_RANKS,
            memosprite_raw=_memosprite_raw(), memo_skill_level=1,
        )
        assert char.memo_skill_level == 2

    # ── E4 送你一颗橙晖琥珀 ───────────────────────────
    def test_e4_storm_crit_damage_per_excess_speed(self):
        """E4：与【暴风停歇】同一超速计数口径，每点 +2% 暴击伤害（小伊卡继承）。"""
        char = _make_hyacine()
        char.bonus_stats = StatBonus(spd_flat=160)     # 260 速 → 超出 60 整点
        char.skill_trees_raw = self._storm_trace()
        char.rank = 4
        char.ranks_raw = HYACINE_RANKS
        sim = _make_sim(char)
        module = _module(sim)
        assert char.final_stats().spd == pytest.approx(260)
        assert module._storm_excess_points(char) == 60
        assert char.final_stats().crit_dmg == pytest.approx(0.50 + 60 * 0.02)
        module._summon_memosprite(sim, char)
        stats = module.memosprite_stats(sim)
        assert stats is not None
        assert stats.crit_dmg == pytest.approx(1.70)
        # 未达 200 速阈值：不挂 E4 buff
        slow = _make_hyacine()
        slow.skill_trees_raw = self._storm_trace()
        slow.rank = 4
        slow.ranks_raw = HYACINE_RANKS
        slow_sim = _make_sim(slow)
        assert slow.final_stats().crit_dmg == pytest.approx(0.50)
        assert not [b for b in slow.buff_mgr.buffs if b.id == E4_CRIT_BUFF_ID]

    def test_e4_excess_points_capped_like_storm_trace(self):
        """E4 沿用行迹 200 点封顶（E4 文案无上限，按同一计数规则保守实现）。"""
        char = _make_hyacine()
        char.bonus_stats = StatBonus(spd_flat=400)     # 500 速 → 超出 300 → 封顶 200
        char.skill_trees_raw = self._storm_trace()
        char.rank = 4
        char.ranks_raw = HYACINE_RANKS
        sim = _make_sim(char)
        module = _module(sim)
        assert char.final_stats().spd == pytest.approx(500)
        assert module._storm_excess_points(char) == 200
        assert char.final_stats().crit_dmg == pytest.approx(0.50 + 200 * 0.02)

    # ── E5 红霞映入海的背面 ───────────────────────────
    def test_e5_memo_talent_level_recorded(self):
        """E5：忆灵天赋等级 +1 只记录（数值仍为实测常量），并在首次技能日志说明。"""
        sim, char, module = self._sim_with_ranks(5)
        assert module.memo_talent_level == 2
        assert module.memo_talent_note_pending is True
        sim.step(PlayerAction(unit_id="hyacine", skill_type=SkillType.SKILL, target_id="e1"))
        assert "忆灵天赋等级 2" in sim.logs[-1].notes
        assert "实测常量" in sim.logs[-1].notes
        # 等级已记录，但自动治疗数值仍是模块常量（不随等级变化）
        assert module.memo_talent_level == 2
        assert AUTO_HEAL_PCT == pytest.approx(0.02)

    # ── E6 天空…应我的祈愿 ───────────────────────────
    def test_e6_clear_ratio_and_res_pen_aura(self):
        """E6：忆灵技清空比例改为 12%（覆盖忆灵技 #2=50%）；小伊卡在场全队抗穿 +20%。"""
        sim, char, module = self._sim_with_ranks(6)
        module._summon_memosprite(sim, char)
        assert char.final_stats().res_pen == pytest.approx(0.20)
        module.cumulative_healing = 1000.0
        module._execute_memo_skill(sim, char)
        # 只清空 12%，保留 88%（忆灵技自身 #2 = 50% 被星魂覆盖）
        assert module.cumulative_healing == pytest.approx(880.0)

    def test_e6_res_pen_removed_when_memo_leaves(self):
        """E6：小伊卡离场后移除全队抗性穿透 buff。"""
        sim, char, module = self._sim_with_ranks(6)
        module._summon_memosprite(sim, char)
        assert char.final_stats().res_pen == pytest.approx(0.20)
        module.memosprite_hp = 1
        char.current_hp -= 1000
        module._check_auto_heal(sim)
        assert not module.memosprite_alive
        assert char.final_stats().res_pen == pytest.approx(0.0)
        assert not [b for b in char.buff_mgr.buffs if b.id == E6_RES_PEN_BUFF_ID]
