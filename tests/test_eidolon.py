"""星魂数据解析与通用技能等级加成测试。"""

from __future__ import annotations

import pytest

from src.core.eidolon import (
    Eidolon,
    get_rank_param,
    parse_eidolons,
    rank_memo_talent_level_bonus,
    rank_skill_level_bonuses,
)
from src.core.skill import SkillType


RAW_RANKS = {
    "1": {
        "id": 101,
        "name": "一魂",
        "desc": "终结技等级+2，最多不超过<unbreak>15</unbreak>级。",
        "param_list": [],
    },
    "3": {
        "id": 103,
        "name": "三魂",
        "desc": "战技等级+2，最多不超过<unbreak>15</unbreak>级；普攻等级+1，最多不超过<unbreak>10</unbreak>级。",
        "param_list": [],
    },
    "4": {
        "id": 104,
        "name": "四魂",
        "desc": "伤害提高<unbreak>#1[i]%</unbreak>。",
        "param_list": [0.5],
    },
}


class TestParseEidolons:
    def test_parse(self):
        eidolons = parse_eidolons(RAW_RANKS)
        assert set(eidolons) == {1, 3, 4}
        assert isinstance(eidolons[1], Eidolon)
        assert eidolons[4].name == "四魂"

    def test_clean_desc_removes_tags(self):
        eidolon = parse_eidolons(RAW_RANKS)[1]
        assert "<unbreak>" not in eidolon.clean_desc()
        assert "终结技等级+2" in eidolon.clean_desc()

    def test_empty_or_invalid(self):
        assert parse_eidolons(None) == {}
        assert parse_eidolons({"x": {"name": "bad"}}) == {}
        assert parse_eidolons({"2": None}) == {}


class TestRankSkillLevelBonuses:
    def test_rank0_no_bonus(self):
        assert rank_skill_level_bonuses(RAW_RANKS, 0) == {}

    def test_e1_ultra_bonus(self):
        assert rank_skill_level_bonuses(RAW_RANKS, 1) == {SkillType.ULTRA: 2}

    def test_multiple_bonus_accumulates(self):
        bonuses = rank_skill_level_bonuses(RAW_RANKS, 3)
        assert bonuses == {
            SkillType.ULTRA: 2,
            SkillType.SKILL: 2,
            SkillType.NORMAL: 1,
        }


class TestGetRankParam:
    def test_param(self):
        assert get_rank_param(RAW_RANKS, 4, 0, 0.0) == pytest.approx(0.5)

    def test_missing_rank_or_index(self):
        assert get_rank_param(RAW_RANKS, 2, 0, 0.0) == pytest.approx(0.0)
        assert get_rank_param(RAW_RANKS, 4, 3, 9.0) == pytest.approx(9.0)


# 风堇 1409 星魂（E3 含忆灵技+1，E5 含忆灵天赋+1——后者的文案里含有子串「天赋等级+1」）
HYACINE_RANKS = {
    "1": {
        "id": 140901,
        "name": "呵护黑夜中的烛火",
        "desc": "风堇处于【雨过天晴】状态时，我方全体目标生命上限额外提高<unbreak>#1[i]%</unbreak>。",
        "param_list": [0.5, 0.08],
    },
    "2": {
        "id": 140902,
        "name": "请来我的庭院坐坐",
        "desc": "我方目标生命值降低时，速度提高<unbreak>#1[i]%</unbreak>，持续<unbreak>#2[i]</unbreak>回合。",
        "param_list": [0.3, 2],
    },
    "3": {
        "id": 140903,
        "name": "出发！向阳的历险",
        "desc": (
            "终结技等级+2，最多不超过<unbreak>15</unbreak>级；"
            "普攻等级+1，最多不超过<unbreak>10</unbreak>级；"
            "忆灵技等级+1，最多不超过<unbreak>10</unbreak>级。"
        ),
        "param_list": [],
    },
    "4": {
        "id": 140904,
        "name": "送你一颗橙晖琥珀",
        "desc": "行迹【暴风停歇】获得强化，每超过<unbreak>#1[i]</unbreak>点速度，暴击伤害额外提高。",
        "param_list": [1, 0.02],
    },
    "5": {
        "id": 140905,
        "name": "红霞映入海的背面",
        "desc": (
            "战技等级+2，最多不超过<unbreak>15</unbreak>级；"
            "天赋等级+2，最多不超过<unbreak>15</unbreak>级；"
            "忆灵天赋等级+1，最多不超过<unbreak>10</unbreak>级。"
        ),
        "param_list": [],
    },
    "6": {
        "id": 140906,
        "name": "天空…应我的祈愿",
        "desc": "小伊卡施放忆灵技清空累计治疗数值改为<unbreak>#1[i]%</unbreak>。",
        "param_list": [0.12, 0.2],
    },
}


class TestMemoSkillLevelBonuses:
    """E3/E5 的忆灵技等级、忆灵天赋等级识别（记忆命途专用）。"""

    def test_e3_memo_skill_maps_to_memo_dnskill(self):
        bonuses = rank_skill_level_bonuses(HYACINE_RANKS, 3)
        assert bonuses[SkillType.MEMO_DNSKILL] == 1
        assert bonuses[SkillType.ULTRA] == 2
        assert bonuses[SkillType.NORMAL] == 1

    def test_e5_memo_talent_not_counted_as_talent(self):
        """「忆灵天赋等级+1」不能被当成「天赋等级+1」：天赋只算 E5 的 +2。"""
        bonuses = rank_skill_level_bonuses(HYACINE_RANKS, 5)
        assert bonuses[SkillType.SKILL] == 2
        assert bonuses[SkillType.TALENT] == 2      # 不能是 3
        assert bonuses[SkillType.MEMO_DNSKILL] == 1
        assert SkillType.TALENT in bonuses

    def test_memo_talent_level_bonus(self):
        assert rank_memo_talent_level_bonus(HYACINE_RANKS, 0) == 0
        assert rank_memo_talent_level_bonus(HYACINE_RANKS, 4) == 0
        assert rank_memo_talent_level_bonus(HYACINE_RANKS, 5) == 1
        assert rank_memo_talent_level_bonus(HYACINE_RANKS, 6) == 1

    def test_memo_talent_not_in_skill_bonuses(self):
        """忆灵天赋没有对应 SkillType：不会凭空产生新的技能等级项。"""
        bonuses = rank_skill_level_bonuses(HYACINE_RANKS, 6)
        assert set(bonuses) == {
            SkillType.ULTRA, SkillType.NORMAL,
            SkillType.SKILL, SkillType.TALENT,
            SkillType.MEMO_DNSKILL,
        }
