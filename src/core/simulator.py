"""战斗模拟引擎。

主循环：
    while not 战斗结束:
        1. ActionQueue.next_actor() 取 AV 最小单位
        2. 单位行动（角色执行技能 / 怪物行动 / 阿哈时刻）
        3. 结算伤害、buff 生效/失效
        4. 更新 SP、能量、韧性
        5. 怪物行动后恢复韧性（如已击破）
        6. 重新计算行动队列（速度可能变化）

操作序列：
    用户预定义的操作列表，按 AV 顺序执行。
    每个操作 = (unit_id, skill_id, target_id)
    若无预定义操作，则使用默认逻辑（普攻优先）。

阿哈机制：
    - 笑点 > 0 时阿哈入队
    - 阿哈行动时触发阿哈时刻：所有欢愉角色按参演编号释放欢愉技
    - 阿哈时刻结束后：清空笑点、好活当赏 += 本次笑点数、笑点 = 欢愉角色数
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from .av_system import ActionEntry, ActionQueue, AV_PER_ACTION
from .buff import Buff, BuffDuration, BuffManager, StackRule
from .damage import (
    DamageBreakdown,
    DamageContext,
    DamageType,
    DefenseContext,
    calculate_damage,
    damage_breakdown,
    ELATION_BASE_LEVEL_80,
)
from .skill import DEFAULT_ANIM_TIMES, Skill, SkillType, get_skill_by_type
from .sp import SkillPoint
from .stats import BaseStats, FinalStats, StatBonus, StatCalculator

if TYPE_CHECKING:
    from .characters.base import CharacterModule


# ── 战斗单位 ──────────────────────────────────────────────


@dataclass
class EnemyState:
    """怪物状态（开发文档 6.5）。"""

    unit_id: str
    name: str
    max_toughness: float
    current_toughness: float
    weakness_elements: list[str]
    is_broken: bool = False
    level: int = 80
    speed: float = 100.0             # 行动速度（默认 100，进队列用）
    resistance: dict[str, float] = field(default_factory=dict)  # {属性: 抗性}
    def_reduce: float = 0.0  # 敌方减防（模块各自维护贡献值，增量式累加/撤销）
    vulnerability: float = 0.0  # 敌方易伤（同上，增量式管理，如千冶【煞火缠身】）
    crit_dmg_taken: float = 0.0  # 目标受到的暴击伤害提高（光锥【炼狱】等）
    crit_dmg_taken_by_unit: dict[str, float] = field(default_factory=dict)  # 按装备者额外提高
    max_hp: float = 100000.0   # 生命值上限
    current_hp: float | None = None  # 当前生命值（None = 战斗开始满血，取 max_hp）
    # 减伤 / 抗性 / 防御 buff（由 BuffManager 管理）
    buff_mgr: BuffManager = field(default_factory=lambda: BuffManager(unit_id=""))

    def __post_init__(self) -> None:
        self.buff_mgr.unit_id = self.unit_id
        if self.current_hp is None:
            self.current_hp = self.max_hp

    @property
    def is_dead(self) -> bool:
        """是否已死亡（HP 归零）。"""
        return self.current_hp <= 0

    def reduce_toughness(self, amount: float, element: str) -> bool:
        """削减韧性，返回是否触发击破。

        非弱点属性不削韧。
        韧性归零且未击破时触发击破状态。
        """
        if element not in self.weakness_elements:
            return False
        self.current_toughness = max(0, self.current_toughness - amount)
        if self.current_toughness <= 0 and not self.is_broken:
            self.is_broken = True
            return True
        return False

    def reduce_defense(self, rate: float) -> None:
        """设置敌方全体减防（由角色模块维护，如不死途【饲饵】）。"""
        self.def_reduce = rate

    def recover_toughness(self) -> None:
        """怪物自己行动后恢复韧性（满血）。"""
        self.current_toughness = self.max_toughness
        self.is_broken = False


@dataclass
class CharacterUnit:
    """战斗中的角色单位。"""

    unit_id: str
    name: str
    path: str                # 命途（"Elation" 等）
    element: str             # 属性
    level: int = 80
    base_stats: BaseStats = field(default_factory=BaseStats)
    bonus_stats: StatBonus = field(default_factory=StatBonus)  # 光锥+遗器
    skills: dict[str, Skill] = field(default_factory=dict)
    buff_mgr: BuffManager = field(default_factory=lambda: BuffManager(unit_id=""))
    energy: float = 0
    initial_energy: float = 0.0  # 战斗开始初始能量（freesr sp_value，setup 时应用）
    # 欢愉系统
    laugh_point: float = 0   # 笑点（动态资源）
    # 好活当赏以 buff 形式存在，由 buff_mgr 管理
    is_elation: bool = False  # 是否欢愉命途
    elation_skill_index: int = 0  # 欢愉技参演编号
    elation_skill_level: int = 1  # 欢愉技等级（识别逻辑 TODO，暂只存储）
    char_id: str = ""        # nanoka 角色 ID（用于加载头像，空表示无头像）
    current_hp: float = 0.0  # 当前生命值（我方 HP 模型：setup() 初始化为面板生命上限，
    #                        生命消耗/回复由角色模块读写；上限取 final_stats().hp）
    skill_trees_raw: dict = field(default_factory=dict)  # 原始行迹（模块读额外能力参数用）
    rank: int = 0                # 星魂等级 0~6（freesr data.rank / UI 队伍配置）
    ranks_raw: dict = field(default_factory=dict)  # nanoka ranks 原始数据（星魂效果模块用）
    overflow_energy: float = 0.0       # 当前溢出能量（百炼骨等机制）
    overflow_energy_max: float = 0.0   # 溢出能量上限（0=不启用）
    lightcone_id: str = ""             # 装备光锥 nanoka ID（空=未装备）
    lightcone_rank: int = 1            # 光锥叠影等级 1~5
    lightcone_params: list[float] = field(default_factory=list)  # 当前叠影参数
    lightcone_name: str = ""           # 装备光锥名称（展示用）
    memosprite_raw: dict = field(default_factory=dict)  # nanoka memosprite 原始数据
    memo_skill_level: int = 1         # 忆灵技等级（全局 SpinBox）
    relic_set_counts: dict[str, int] = field(default_factory=dict)  # {遗器套装ID: 件数}
    relic_set_effects: dict[str, dict] = field(default_factory=dict)  # {套装ID: {"2": [...], "4": [...]}}

    def __post_init__(self) -> None:
        self.buff_mgr.unit_id = self.unit_id
        self.is_elation = self.path == "Elation"

    def final_stats(self) -> FinalStats:
        """计算当前最终面板（含 buff）。"""
        buff_bonus = self.buff_mgr.total_bonus()
        # 好活当赏累加：从所有 TURNS_SELF_END 类型的好活当赏 buff 取 value 之和
        good_joke_total = self._sum_good_joke()
        bonus = self.bonus_stats.add(buff_bonus)
        bonus.good_joke = good_joke_total
        calc = StatCalculator(base=self.base_stats, bonus=bonus)
        final = calc.final()
        # 笑点是动态资源，直接覆盖
        final.laugh_point = self.laugh_point
        return final

    def _sum_good_joke(self) -> float:
        """累加所有"好活当赏"buff 的点数。

        好活当赏以独立 buff 形式存在（每个独立计时），name="好活当赏"。
        """
        return sum(b.value for b in self.buff_mgr.buffs if b.name == "好活当赏")


@dataclass
class DamageRecord:
    """单段伤害记录：技能类型 × 伤害类型双维度。

    追加攻击（FOLLOW_UP）可造成任何伤害类型（常规/击破/超击破/持续/欢愉），
    因此每个伤害段同时标注 skill_type 与 damage_type。
    部分伤害同时属于两种技能类型（如千冶天赋触发的战技：既按战技施放、
    又被视为追加攻击），用 secondary_skill_type 标注第二种类型。
    """

    value: float
    skill_type: SkillType
    damage_type: DamageType
    element: str = ""
    target_id: str = ""
    secondary_skill_type: SkillType | None = None  # 同时属于的第二种技能类型（无则 None）
    # 各乘区数值（UI「伤害明细」双击展开用；旧快照 / 手动构造的记录可能为 None）
    breakdown: DamageBreakdown | None = None


@dataclass
class ActionLog:
    """单次行动日志（用于 UI 展示）。"""

    av: float                          # 行动者当时的 AV（单位自身）
    total_av: float                    # 战斗累计总行动值
    actor_id: str
    actor_name: str
    action_type: str                   # "normal"/"skill"/"ultra"/"monster"/"aha_moment"/"follow_up"/...
    target_id: str = ""
    damages: list[float] = field(default_factory=list)  # 每段伤害
    damage_records: list[DamageRecord] = field(default_factory=list)  # 每段伤害明细（技能类型×伤害类型）
    total_damage: float = 0
    sp_after: int = 3
    energy_after: float = 0
    enemy_broken: bool = False         # 本次行动是否触发击破
    notes: str = ""                    # 备注（如"欢愉技"、"超击破"）


# ── 操作序列 ──────────────────────────────────────────────


@dataclass
class PlayerAction:
    """玩家预定义操作。"""

    unit_id: str
    skill_type: SkillType              # 普攻/战技/终结技/...
    target_id: str = ""                # 目标怪物
    notes: str = ""


@dataclass
class EnemyAttack:
    """配置的敌方攻击（木桩攻击调度）。"""

    total_av: float                    # 攻击发生时对应的总行动值
    source_enemy_index: int = 0        # 释放攻击的敌方目标（0-4，对应场上第几个敌人）
    attack: float = 0.0                # 本次攻击攻击力
    target_indices: list[int] = field(default_factory=list)  # 本次攻击选取的角色（多选）
    energy_recover: float = 0.0        # 本次攻击为角色恢复的能量（普通回能，吃能量恢复效率）


@dataclass
class AnimationWindow:
    """一段技能动画（交互模拟专用）。

    规则（与用户确认的口径一致）：

    - 角色一次行动的主伤害 + 追击链（on_skill_end / on_post_skill）全部结算完之后，
      如果该技能配置了动画时长（> 0）且模拟器处于交互模式（``anim_enabled``），
      就产生一段「行动动画」，并把「回合结束结算」（buff tick_turn_end /
      on_turn_end / 行动队列推进）**延迟**到整条动画链播完时执行；
    - 动画播放期间可以插入任意数量的终结技（能量够即可）：终结技的**伤害立即结算**
      （插入点 = 追击链之后、回合结束之前），但它的**动画排到队尾**，
      等前面的动画播完再播（FIFO，与插入顺序一致）；
    - 动画时长只决定播放长度，**不推进 AV**；界面按真实时间倒计时，
      超时自动播完并进入下一段（都播完后才执行回合结束结算）。
    """

    unit_id: str                       # 行动者 / 施放者
    actor_name: str
    skill_type: str                    # 技能类型键（normal/skill/ultra/...）
    skill_name: str
    duration: float                    # 本段动画总时长（秒）
    remaining: float                   # 剩余时长（秒）
    defers_turn: bool = False          # 是否为「主行动」动画（播完才执行回合结束结算）
    log_index: int = -1                # 对应日志下标
    # 挂在本段动画上的延迟回能：[(unit_id, 数量, 是否固定值, 日志下标)]
    # 本段真正开始播放时才发放（插队终结技的动画排在队尾，能量不能提前到账）
    energy_credits: list[tuple[str, float, bool, int | None]] = field(
        default_factory=list, repr=False
    )

    @property
    def elapsed(self) -> float:
        """已播放时长（秒）。"""
        return max(0.0, self.duration - self.remaining)


# ── 战斗模拟器 ────────────────────────────────────────────


# 追加段动画：日志 action_type → (动画类型键, 展示名)
# 追击攻击 / 忆灵技 / 秘技的日志由 make_follow_up_log() 创建，按此表登记动画段。
_EXTRA_ANIM_KINDS: dict[str, tuple[str, str]] = {
    "follow_up": ("follow_up", "追加攻击"),
    "memo_skill": ("memo_dnskill", "忆灵技"),
    "technique": ("technique", "秘技"),
}


class BattleEndReason(Enum):
    """战斗结束原因。"""

    MAX_TURNS = "max_turns"
    MAX_AV = "max_av"
    ALL_ENEMIES_DEAD = "all_enemies_dead"
    NO_ACTIONS = "no_actions"


@dataclass
class BattleResult:
    """战斗结果。"""

    logs: list[ActionLog] = field(default_factory=list)
    total_damage: float = 0
    total_turns: int = 0
    total_av: float = 0                 # 战斗累计总行动值
    final_av: float = 0
    end_reason: BattleEndReason = BattleEndReason.MAX_AV
    aha_count: int = 0                  # 阿哈时刻触发次数
    final_laugh_point: float = 0
    final_sp: int = 3


@dataclass
class BattleSimulator:
    """战斗模拟引擎。

    用法：
        sim = BattleSimulator(
            characters=[char1, char2, ...],
            enemies=[enemy1],
            max_turns=10,
        )
        sim.setup()
        result = sim.run(actions=[...])
    """

    characters: list[CharacterUnit]
    enemies: list[EnemyState]
    max_av: float = 300.0              # 战斗结束条件：总行动值达到此值
    max_turns: int = 1000              # 备用安全网（防死循环）
    initial_sp: int = 3
    rng_seed: int = 0                  # 多敌人随机目标用固定种子（可复现）
    enemy_attacks: list[EnemyAttack] = field(default_factory=list)  # 敌方攻击配置

    # 内部状态
    action_queue: ActionQueue = field(default_factory=ActionQueue)
    sp: SkillPoint = field(default_factory=SkillPoint)
    logs: list[ActionLog] = field(default_factory=list)
    total_damage: float = 0
    total_av: float = 0                # 战斗累计总行动值
    aha_count: int = 0
    aha_entry: ActionEntry | None = None  # 阿哈在行动条上的实例
    current_turn: int = 0
    # 角色技能模块（unit_id → 模块实例），由 setup() 按 char.char_id 挂载
    char_modules: dict[str, CharacterModule] = field(default_factory=dict)
    # 光锥效果模块（装备者 unit_id → 模块实例），由 setup() 按 char.lightcone_id 挂载
    lightcone_modules: dict[str, Any] = field(default_factory=dict)
    # 遗器套装效果模块（装备者 unit_id → 模块列表）
    relic_modules: dict[str, list[Any]] = field(default_factory=dict)
    # advance_av() 已推进到的行动者（手动推进键幂等标记；交互模式用）
    pending_av_actor: str | None = None
    # 行动条倒计时单位（倒计时 unit_id → 所属角色 unit_id）
    # 如千冶无量忿怒倒计时：倒计时行动时触发模块 on_countdown（结界解除）
    countdown_units: dict[str, str] = field(default_factory=dict)
    # 敌方攻击调度（行动条上的调度 unit_id → EnemyAttack 配置）
    _enemy_attack_map: dict[str, EnemyAttack] = field(default_factory=dict)
    # 行动令牌：每次技能施放（_resolve_skill）递增。
    # 一次行动内的所有命中（主伤害 + 模块 on_skill_end 追击链）共享同一令牌，
    # 供模块按"行动"粒度去重（如千冶天赋"每次攻击 +1 充能"——不死途终结技
    # 后的强化追击/婪酣追击链整体视为一次行动）。模块可用 begin_new_action()
    # 主动开启新行动（如千冶天赋额外施放的战技为独立行动）。
    action_token: int = 0
    # 冻结令牌：当前行动（_resolve_skill 入口）的 action_token。
    # 模块在 on_skill_end 中追加"全体/随机/相邻"伤害时用它作为去重键，
    # 保证这些命中与主伤害同属一次行动（不因 on_attack_hit 内的
    # begin_new_action 而改变）。每次 _resolve_skill 时重算，无需快照。
    frozen_action_token: int = 0
    # 技能动画时长配置（类型键 → 秒，见 skill.DEFAULT_ANIM_TIMES）。
    # 单个 Skill.anim_time 不为 None 时优先用技能自带值。
    anim_times: dict[str, float] = field(
        default_factory=lambda: dict(DEFAULT_ANIM_TIMES)
    )
    # 是否开启技能动画窗口：交互模拟为 True；一次性 run() 保持 False（行为不变）
    anim_enabled: bool = False
    # 动画链（FIFO）：队首正在播放，队尾是后插入的动画（如插队终结技）。
    # 主行动动画 defers_turn=True，整条链播完才执行回合结束结算。
    anim_queue: list[AnimationWindow] = field(default_factory=list)
    # 本次技能结算中产生的追加段动画（追击攻击 / 忆灵技 / 秘技）：
    # 先暂存，等该技能自己的动画段入队后按产生顺序追加到队尾。
    _pending_anims: list[AnimationWindow] = field(default_factory=list, repr=False)
    # 暂存能量（等本次行动的动画开始时发放）：[(unit_id, 数量, 是否固定值, 日志下标)]
    # 用于"动画开始才回能"的效果（技能自身回能、A4、光锥 23038、不死途天赋等）
    _pending_energy: list[tuple[str, float, bool, int | None]] = field(
        default_factory=list, repr=False
    )
    # 最近一次行动内插入的终结技次数（新行动动画入队时清零，供界面展示）
    anim_insertions: int = 0
    # 被动画链延迟的回合结束结算（全部播完后执行）；存 unit_id 便于快照
    _deferred_turn_unit: str | None = field(default=None, repr=False)
    # 已完成「回合开始结算」的单位（每回合只执行一次 buff tick + on_turn_start 钩子）
    _turn_started_unit: str | None = field(default=None, repr=False)

    @property
    def anim_window(self) -> AnimationWindow | None:
        """当前正在播放的动画（队首）；无动画时为 None。"""
        return self.anim_queue[0] if self.anim_queue else None

    def setup(self) -> None:
        """战斗初始化。"""
        # 重置随机数发生器（固定种子，保证多敌人随机目标可复现）。
        # 暴击判定使用独立随机流：固定种子下同样可复现，且不会改变随机目标序列。
        self._rng = random.Random(self.rng_seed)
        self._crit_rng = random.Random(self.rng_seed + 0x9E3779B9)

        # SP
        self.sp = SkillPoint(initial=self.initial_sp)

        # 初始能量（freesr sp_value，钳制到能量上限；默认 0 保持原行为）
        # 我方 HP：战斗开始满血（面板生命上限，含遗器/行迹，不含战斗内 buff）
        for char in self.characters:
            char.energy = min(char.initial_energy, char.base_stats.energy_max)
            char.current_hp = char.final_stats().hp

        # 行动队列
        self.action_queue = ActionQueue()
        for char in self.characters:
            self.action_queue.add(ActionEntry(
                unit_id=char.unit_id,
                name=char.name,
                speed=char.base_stats.spd_base,
                current_av=AV_PER_ACTION / char.base_stats.spd_base,
                is_monster=False,
            ))
        for enemy in self.enemies:
            spd = enemy.speed
            if spd <= 0:
                # 速度 0 的怪物（如木桩）：不进入行动队列，永不行动
                continue
            self.action_queue.add(ActionEntry(
                unit_id=enemy.unit_id,
                name=enemy.name,
                speed=spd,
                current_av=AV_PER_ACTION / spd,
                is_monster=True,
            ))

        # 敌方攻击调度：木桩速度 0，但按配置的总行动值强制行动
        self._enemy_attack_map = {}
        for i, atk in enumerate(self.enemy_attacks):
            unit_id = f"__enemy_attack_{i}__"
            self._enemy_attack_map[unit_id] = atk
            self.action_queue.add(ActionEntry(
                unit_id=unit_id,
                name=f"敌方攻击{i + 1}",
                speed=1.0,               # 占位（AV 由 total_av 直接指定，不用此速度）
                current_av=atk.total_av,  # 行动值推进到该值即强制行动
                is_monster=True,
            ))

        # 欢愉系统初始化
        elation_chars = [c for c in self.characters if c.is_elation]
        if elation_chars:
            # 战斗开始：所有欢愉角色获得 20 点好活当赏
            for char in elation_chars:
                char.buff_mgr.add(Buff(
                    id=f"good_joke_init_{char.unit_id}",
                    name="好活当赏",
                    stat="good_joke",
                    value=20,
                    duration_type=BuffDuration.PERMANENT,  # 初始 20 点永久（不衰减）
                    duration_count=-1,
                    source_unit=char.unit_id,
                    stack_rule=StackRule.STACK_ALWAYS,
                ))
            # 笑点 = 欢愉角色数量
            self._grant_laugh_point(len(elation_chars))

        # 光锥/遗器先进战：确保角色秘技等进战动作能吃到光锥/遗器常驻 buff。
        self._init_lightcone_modules()
        self._init_relic_modules()
        # 角色技能模块挂载（按 char.char_id 查注册表）
        self._init_char_modules()

        # 进战速度同步：光锥/遗器的速度 buff 已挂载后，用最终速度重算行动队列。
        # 保留战前已生效的拉条比例（如翁瓦克 40% 行动提前）。
        for entry in self.action_queue.entries:
            if entry.is_monster or entry.unit_id.startswith("__enemy_attack"):
                continue
            char = self._get_character(entry.unit_id)
            if char is None or entry.speed <= 0:
                continue
            old_base_av = AV_PER_ACTION / entry.speed
            pull_factor = entry.current_av / old_base_av if old_base_av > 0 else 1.0
            final_spd = char.final_stats().spd
            if final_spd > 0:
                entry.speed = final_spd
                entry.current_av = (AV_PER_ACTION / final_spd) * pull_factor

        self.pending_av_actor = None
        self._turn_started_unit = None
        self._pending_energy = []
        # 战斗开始时由 on_battle_start 产生的秘技进战动画（交互模式）：
        # 没有待结算的回合结束，播完就回到「待推进」
        self._flush_pending_anims()

    def _grant_laugh_point(self, amount: float) -> None:
        """获得笑点（若为首次则阿哈入队）。"""
        was_zero = all(c.laugh_point == 0 for c in self.characters if c.is_elation)
        for char in self.characters:
            if char.is_elation:
                char.laugh_point += amount
        # 阿哈入队（若之前不在队列）
        if was_zero and amount > 0:
            self._spawn_aha()

    def _spawn_aha(self) -> None:
        """阿哈加入行动条（一场战斗仅召唤最先的一只）。"""
        elation_chars = [c for c in self.characters if c.is_elation]
        if not elation_chars:
            return
        # 若阿哈已在行动条上，则不重复召唤
        if self.aha_entry is not None:
            return
        # 按速度降序排序
        sorted_chars = sorted(elation_chars, key=lambda c: c.final_stats().spd, reverse=True)
        weights = [5, 10, 20, 50]  # 分母
        aha_speed = 80
        for i, char in enumerate(sorted_chars[:4]):
            aha_speed += char.final_stats().spd / weights[i]
        self.aha_entry = ActionEntry(
            unit_id="__aha__",
            name="阿哈",
            speed=aha_speed,
            current_av=AV_PER_ACTION / aha_speed,
            is_monster=False,
        )
        self.action_queue.add(self.aha_entry)

    def _remove_aha(self) -> None:
        """阿哈离开行动条。"""
        if self.aha_entry:
            self.action_queue.remove("__aha__")
            self.aha_entry = None

    # ── 行动条倒计时 ──────────────────────────────────────

    def add_countdown(
        self,
        owner: CharacterUnit,
        *,
        speed: float,
        name: str = "倒计时",
    ) -> str:
        """在行动序列上插入倒计时单位（如千冶无量忿怒倒计时）。

        倒计时固定速度（如 70），回合开始时触发所属角色模块的 on_countdown
        （结界解除等），随后从行动条移除。同角色已有倒计时时先移除旧的
        （刷新位置）。

        Args:
            owner: 所属角色
            speed: 倒计时速度
            name: 显示名

        Returns: 倒计时单位 ID
        """
        unit_id = f"__countdown_{owner.unit_id}__"
        self._remove_countdown(unit_id)
        self.countdown_units[unit_id] = owner.unit_id
        self.action_queue.add(ActionEntry(
            unit_id=unit_id,
            name=name,
            speed=speed,
            current_av=AV_PER_ACTION / speed,
            is_monster=False,
        ))
        return unit_id

    def _remove_countdown(self, unit_id: str) -> None:
        """从行动条移除倒计时单位。"""
        if unit_id in self.countdown_units:
            self.action_queue.remove(unit_id)
            del self.countdown_units[unit_id]

    def is_auto_unit(self, actor: ActionEntry) -> bool:
        """该行动者是否自动行动（怪物/阿哈/倒计时/敌方攻击），无需玩家选择技能。"""
        return (
            actor.is_monster
            or actor.unit_id == "__aha__"
            or actor.unit_id in self.countdown_units
            or actor.unit_id in self._enemy_attack_map
        )

    def run(self, actions: list[PlayerAction] | None = None) -> BattleResult:
        """执行战斗模拟。

        战斗结束条件：累计总行动值达到 max_av（默认 300）。

        Args:
            actions: 玩家预定义操作列表（按顺序执行）。
                     若为 None，则使用默认逻辑（普攻优先，SP 足够时用战技）。
        """
        action_idx = 0
        actions = actions or []
        actor: ActionEntry | None = None
        # 一次性模拟没有真实时间：强制播完动画链（交互模式的动画在此收尾），
        # 结束后恢复原设置，避免影响调用方后续的交互操作。
        self.finish_all_animations()
        anim_enabled_before = self.anim_enabled
        self.anim_enabled = False
        try:
            while self.total_av < self.max_av and self.current_turn < self.max_turns:
                # 全部敌人死亡：战斗强制结束
                if not self.enemies:
                    break
                # 取下一个行动者
                if not self.action_queue.entries:
                    break
                actor = self.action_queue.next_actor()
                # 防死循环：单个单位 AV 异常大
                if actor.current_av > 10000:
                    break

                self.current_turn += 1
                # 累计总行动值（本次行动消耗的 AV = 行动者当前 AV，一次性模式自动推进）
                self.total_av += actor.current_av

                # 阿哈时刻
                if actor.unit_id == "__aha__":
                    self._trigger_aha_moment()
                    continue

                # 倒计时（如无量忿怒倒计时）：触发所属模块 on_countdown 后移除
                if actor.unit_id in self.countdown_units:
                    self._countdown_act(actor)
                    continue

                # 敌方攻击（配置调度，木桩速度 0 也强制行动）
                if actor.unit_id in self._enemy_attack_map:
                    self._enemy_attack_act(actor)
                    continue

                # 怪物行动
                if actor.is_monster:
                    self._monster_act(actor)
                    continue

                # 角色行动
                char = self._get_character(actor.unit_id)
                if char is None:
                    self.action_queue.advance()
                    continue

                # 决定操作
                action: PlayerAction | None = None
                if action_idx < len(actions):
                    # 找到属于当前角色的下一个操作
                    for i in range(action_idx, len(actions)):
                        if actions[i].unit_id == char.unit_id:
                            action = actions[i]
                            action_idx = i + 1
                            break

                if action is None:
                    # 默认逻辑：能量满用终结技，SP 够用战技，否则普攻
                    action = self._default_action(char)

                self._character_act(char, action, actor)
        finally:
            self.anim_enabled = anim_enabled_before

        # 判断结束原因
        if not self.enemies:
            end_reason = BattleEndReason.ALL_ENEMIES_DEAD
        elif self.total_av >= self.max_av:
            end_reason = BattleEndReason.MAX_AV
        elif not self.action_queue.entries:
            end_reason = BattleEndReason.NO_ACTIONS
        else:
            end_reason = BattleEndReason.MAX_TURNS

        return BattleResult(
            logs=self.logs,
            total_damage=self.total_damage,
            total_turns=self.current_turn,
            total_av=self.total_av,
            final_av=actor.current_av if actor and self.action_queue.entries else 0,
            end_reason=end_reason,
            aha_count=self.aha_count,
            final_laugh_point=sum(c.laugh_point for c in self.characters if c.is_elation),
            final_sp=self.sp.current,
        )

    # ── 交互模式：步进 / 终结技插队 / 快照回溯 ────────

    def step(self, action: PlayerAction | None = None) -> ActionLog | None:
        """执行一步模拟（交互模式用）。

        - 当前行动者是怪物/阿哈：自动行动，忽略 action 参数
        - 当前行动者是角色：使用 action 执行操作（为 None 时用默认逻辑）

        Returns: 本次行动的 ActionLog；战斗已结束则返回 None
        """
        # 动画链还开着就继续行动（界面来不及插队）：先把动画链播完 = 回合结束结算
        if self.anim_queue:
            self.finish_all_animations()
        # 兜底：结算外残留的追加段（如模块在 on_turn_start 里创建的追击日志）
        self._flush_pending_anims()
        if self.total_av >= self.max_av or self.current_turn >= self.max_turns:
            return None
        if not self.enemies:
            return None
        if not self.action_queue.entries:
            return None

        actor = self.action_queue.next_actor()
        if actor.current_av > 10000:
            return None

        self.current_turn += 1
        # 交互模式：时间推进由 advance_av()（手动推进键）负责，行动本身不推进

        # 阿哈时刻
        if actor.unit_id == "__aha__":
            self._trigger_aha_moment()
            return self.logs[-1] if self.logs else None

        # 倒计时（如无量忿怒倒计时）：触发所属模块 on_countdown 后移除
        if actor.unit_id in self.countdown_units:
            self._countdown_act(actor)
            return self.logs[-1] if self.logs else None

        # 敌方攻击（配置调度，木桩速度 0 也强制行动）
        if actor.unit_id in self._enemy_attack_map:
            self._enemy_attack_act(actor)
            return self.logs[-1] if self.logs else None

        # 怪物行动
        if actor.is_monster:
            self._monster_act(actor)
            return self.logs[-1] if self.logs else None

        # 角色行动
        char = self._get_character(actor.unit_id)
        if char is None:
            self.action_queue.advance()
            return None

        if action is None:
            action = self._default_action(char)

        return self._character_act(char, action, actor)

    def execute_ultra(self, char_index: int, target_id: str = "") -> ActionLog | None:
        """释放终结技（插队，不推进行动队列，不消耗回合）。

        插队位置 = 当前时间（total_av）：交互模式中"行动后插队"停在行动者位置，
        "轮到时插队"在手动推进（advance_av）之后位于下个行动者的位置。

        Args:
            char_index: 角色在队伍中的位置（0-3）
            target_id: 目标敌人 unit_id（空则默认第一个敌人）

        Returns: 终结技的 ActionLog；能量不足或角色不存在则返回 None
        """
        if char_index < 0 or char_index >= len(self.characters):
            return None
        char = self.characters[char_index]

        # 找到终结技
        skill: Skill | None = None
        for s in char.skills.values():
            if s.skill_type == SkillType.ULTRA:
                skill = s
                break
        if skill is None:
            return None

        # 技能解析钩子（同回合行动）：无量忿怒下终结技切换为强化版等
        resolved = self._resolve_skill_override(char, SkillType.ULTRA, skill)
        if resolved is None:
            return None
        skill = resolved

        # 检查能量
        energy_cost = skill.energy_cost or self._get_energy_cost(char, SkillType.ULTRA)
        if char.energy < energy_cost:
            return None

        target_id = target_id or (self.enemies[0].unit_id if self.enemies else "")
        action = PlayerAction(
            unit_id=char.unit_id,
            skill_type=SkillType.ULTRA,
            target_id=target_id,
        )

        log = self._resolve_skill(char, skill, action, entry=None, is_turn=False)
        # 动画在 _resolve_skill 末尾入队（含该终结技自身触发的追击链段）
        return log

    def snapshot(self) -> dict:
        """保存当前完整状态快照（用于交互模式回溯）。"""
        return {
            "characters": copy.deepcopy(self.characters),
            "enemies": copy.deepcopy(self.enemies),
            "action_queue": copy.deepcopy(self.action_queue),
            "sp": copy.deepcopy(self.sp),
            "logs": copy.deepcopy(self.logs),
            "total_damage": self.total_damage,
            "total_av": self.total_av,
            "current_turn": self.current_turn,
            "aha_count": self.aha_count,
            "aha_entry": copy.deepcopy(self.aha_entry),
            "char_modules": copy.deepcopy(self.char_modules),
            "lightcone_modules": copy.deepcopy(self.lightcone_modules),
            "relic_modules": copy.deepcopy(self.relic_modules),
            "pending_av_actor": self.pending_av_actor,
            "countdown_units": dict(self.countdown_units),
            "action_token": self.action_token,
            "anim_queue": copy.deepcopy(self.anim_queue),
            "anim_insertions": self.anim_insertions,
            "deferred_turn_unit": self._deferred_turn_unit,
            "turn_started_unit": self._turn_started_unit,
            "pending_energy": list(self._pending_energy),
            "rng_state": self._rng.getstate() if hasattr(self, "_rng") else None,
            "crit_rng_state": self._crit_rng.getstate() if hasattr(self, "_crit_rng") else None,
        }

    def restore(self, snap: dict) -> None:
        """从快照恢复状态。"""
        self.characters = copy.deepcopy(snap["characters"])
        self.enemies = copy.deepcopy(snap["enemies"])
        self.action_queue = copy.deepcopy(snap["action_queue"])
        self.sp = copy.deepcopy(snap["sp"])
        self.logs = copy.deepcopy(snap["logs"])
        self.total_damage = snap["total_damage"]
        self.total_av = snap["total_av"]
        self.current_turn = snap["current_turn"]
        self.aha_count = snap["aha_count"]
        self.aha_entry = copy.deepcopy(snap["aha_entry"])
        self.char_modules = copy.deepcopy(snap.get("char_modules", {}))
        self.lightcone_modules = copy.deepcopy(snap.get("lightcone_modules", {}))
        self.relic_modules = copy.deepcopy(snap.get("relic_modules", {}))
        self.pending_av_actor = snap.get("pending_av_actor")
        self.countdown_units = dict(snap.get("countdown_units", {}))
        self.action_token = snap.get("action_token", 0)
        self.anim_queue = copy.deepcopy(snap.get("anim_queue") or [])
        self.anim_insertions = int(snap.get("anim_insertions", 0) or 0)
        self._pending_anims = []
        self._deferred_turn_unit = snap.get("deferred_turn_unit")
        self._turn_started_unit = snap.get("turn_started_unit")
        self._pending_energy = list(snap.get("pending_energy") or [])
        # 恢复随机数发生器状态（旧快照无此字段则用种子重置）
        self._rng = random.Random(self.rng_seed)
        rng_state = snap.get("rng_state")
        if rng_state is not None:
            self._rng.setstate(rng_state)
        self._crit_rng = random.Random(self.rng_seed + 0x9E3779B9)
        crit_state = snap.get("crit_rng_state")
        if crit_state is not None:
            self._crit_rng.setstate(crit_state)

    def _get_character(self, unit_id: str) -> CharacterUnit | None:
        for c in self.characters:
            if c.unit_id == unit_id:
                return c
        return None

    def _get_enemy(self, unit_id: str) -> EnemyState | None:
        for e in self.enemies:
            if e.unit_id == unit_id:
                return e
        return None

    def _default_action(self, char: CharacterUnit) -> PlayerAction:
        """默认操作逻辑。"""
        target = self.enemies[0].unit_id if self.enemies else ""
        # 能量满用终结技
        if char.energy >= self._get_energy_cost(char, SkillType.ULTRA):
            return PlayerAction(
                unit_id=char.unit_id,
                skill_type=SkillType.ULTRA,
                target_id=target,
            )
        # 战技不消耗 SP 的角色（如千冶）不受 SP 限制
        skill = get_skill_by_type(char.skills, SkillType.SKILL)
        if skill is not None and skill.sp_cost <= 0:
            return PlayerAction(
                unit_id=char.unit_id,
                skill_type=SkillType.SKILL,
                target_id=target,
            )
        # SP 够用战技
        if self.sp.can_consume(1):
            return PlayerAction(
                unit_id=char.unit_id,
                skill_type=SkillType.SKILL,
                target_id=target,
            )
        # 否则普攻
        return PlayerAction(
            unit_id=char.unit_id,
            skill_type=SkillType.NORMAL,
            target_id=target,
        )

    def _get_energy_cost(self, char: CharacterUnit, skill_type: SkillType) -> float:
        """获取技能能量需求。"""
        for s in char.skills.values():
            if s.skill_type == skill_type:
                return s.energy_cost
        return 90 if skill_type == SkillType.ULTRA else 0

    def _character_act(
        self,
        char: CharacterUnit,
        action: PlayerAction,
        entry: ActionEntry,
    ) -> None:
        """角色执行操作。"""
        # 回合开始（幂等：交互模式下推进到该行动者时已执行过）
        self._begin_turn(char)

        # 获取技能
        skill: Skill | None = None
        for s in char.skills.values():
            if s.skill_type == action.skill_type:
                skill = s
                break
        if skill is None:
            # 回合结束（无对应技能）
            self._end_turn(char)
            return None

        # 技能解析钩子：模块可替换技能（如千冶无量忿怒下普攻/终结技强化版）
        # 或返回 None 拒绝施放（如千冶非无量忿怒/生命≤1 时无法施放战技）
        resolved = self._resolve_skill_override(char, action.skill_type, skill)
        if resolved is None:
            # 技能无效：仍消耗回合，不结算，返回"无法施放"日志
            # （避免与"战斗结束"混淆——step() 返回 None 会被 UI 当作结束）
            self._end_turn(char)
            log = ActionLog(
                av=entry.current_av,
                total_av=self.total_av,
                actor_id=char.unit_id,
                actor_name=char.name,
                action_type=action.skill_type.value.lower(),
                sp_after=self.sp.current,
                energy_after=char.energy,
                notes="无法施放（技能受限）",
            )
            self.logs.append(log)
            return log
        skill = resolved

        return self._resolve_skill(char, skill, action, entry, is_turn=True)

    def _resolve_skill_override(
        self,
        char: CharacterUnit,
        skill_type: SkillType,
        skill: Skill,
    ) -> Skill | None:
        """技能解析钩子：遍历模块，首个"响应"的模块决定实际技能。

        on_resolve_skill(sim, char, skill_type, skill) 返回：
        - 原 skill 对象 → 不参与，继续下一个模块
        - 新 Skill → 替换（如千冶无量忿怒下普攻/终结技强化版）
        - None → 拒绝施放（如千冶无法施放战技：回合照常消耗，无结算）
        """
        for module in self.char_modules.values():
            fn = getattr(module, "on_resolve_skill", None)
            if not callable(fn):
                continue  # 模块未实现该钩子，不参与
            resolved = fn(self, char, skill_type, skill)
            if resolved is None:
                return None  # 模块明确拒绝施放
            if resolved is not skill:
                return resolved  # 模块替换技能
        return skill

    def _resolve_damage_secondary_type(
        self,
        char: CharacterUnit,
        skill_type: SkillType,
    ) -> SkillType | None:
        """主技能伤害段的"额外视为"技能类型：取第一个非 None 的返回值。

        钩子 `damage_secondary_type(sim, char, skill_type)` 由**每个角色模块**
        实现（默认返回 None），`char` 是本次施放技能的角色。典型用法：
        千冶 E2「我方角色施放终结技造成伤害时，被视为发动了追加攻击」——
        返回 FOLLOW_UP，本次终结技的所有主伤害段即计入追加攻击增伤乘区。

        多个模块同时响应时按模块注册顺序（= 队伍顺序）取第一个，语义与
        `_resolve_skill_override` 一致：先注册的模块优先。
        """
        for module in self.char_modules.values():
            fn = getattr(module, "damage_secondary_type", None)
            if not callable(fn):
                continue
            secondary = fn(self, char, skill_type)
            if secondary is not None:
                return secondary
        return None

    def _resolve_skill(
        self,
        char: CharacterUnit,
        skill: Skill,
        action: PlayerAction,
        entry: ActionEntry | None,
        is_turn: bool = True,
    ) -> ActionLog:
        """结算技能效果（SP/能量、伤害、削韧、buff）。

        Args:
            char: 行动角色
            skill: 使用的技能
            action: 玩家操作
            entry: 行动条目（终结技插队时为 None）
            is_turn: True=正常回合行动（推进队列、回合管理）；
                     False=终结技插队（不推进队列、不管理回合）
        """
        # 新行动：令牌递增（本行动主伤害与模块追击链共享）
        self.action_token += 1
        self.frozen_action_token = self.action_token
        # SP / 能量结算
        if skill.sp_cost > 0:
            self.sp.consume(skill.sp_cost)
        elif skill.sp_cost < 0:
            self.sp.recover(-skill.sp_cost)
        if skill.energy_cost > 0:
            char.energy = max(0, char.energy - skill.energy_cost)
            # 溢出能量：施放终结技后清空并恢复相应能量值
            if char.overflow_energy > 0:
                char.energy = min(
                    char.base_stats.energy_max,
                    char.energy + char.overflow_energy,
                )
                char.overflow_energy = 0.0
        # 行动回复能量（能量恢复效率乘区：回复量 × (1 + energy_regen)）
        # - 正常回合：真实技能用解析出的回复值（如普攻 20），预设为 0 时回 20
        # - 终结技插队：仅回复技能自带回能（如不死途 5）；预设终结技无回能则不回
        # 实际发放延迟到本次行动动画播到一半（defer_energy），与游戏内一致
        if is_turn:
            recover = skill.energy_recover or 20
        elif skill.skill_type == SkillType.ULTRA:
            recover = skill.energy_recover
        else:
            recover = 0.0

        # 目标
        target = self._get_enemy(action.target_id) if action.target_id else (
            self.enemies[0] if self.enemies else None
        )

        log = ActionLog(
            av=entry.current_av if entry else 0,
            total_av=self.total_av,
            actor_id=char.unit_id,
            actor_name=char.name,
            action_type=action.skill_type.value.lower(),
            target_id=target.unit_id if target else "",
            sp_after=self.sp.current,
            energy_after=char.energy,
            notes=action.notes,
        )

        # 技能释放钩子（模块在此标记目标、追加伤害/回 SP 等，需在伤害结算前）
        for module in self.char_modules.values():
            self._dispatch_hook(module, "on_skill_cast", self, char, skill, action, target, log)
        lc_module = self.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            self._dispatch_lightcone_hook(
                lc_module, "on_skill_cast", self, char, skill, action, target, log,
            )
        for relic_module in self.relic_modules.get(char.unit_id, []):
            self._dispatch_relic_hook(
                relic_module, "on_skill_cast", self, char, skill, action, target, log,
            )

        # 主日志先入列：模块在 on_attack_hit / on_skill_end 中创建的追加攻击日志
        # 自然排在本行动之后（damages 等字段仍可继续写入，列表是引用）
        self.logs.append(log)
        # 技能自身回能：进暂存，动画播到一半时到账（发放后刷新本日志的能量快照）
        if recover:
            self.defer_energy(char, recover, log=log)

        # 主伤害段的"额外视为"技能类型（如千冶 E2：我方终结技伤害视为追加攻击）：
        # 在伤害结算前分发，本次技能的所有主伤害段共用同一结果
        secondary_type = self._resolve_damage_secondary_type(char, skill.skill_type)

        # 计算伤害
        if target:
            # 冻结本次行动的分发令牌：模块在 on_attack_hit 内 begin_new_action()
            # 会修改 sim.action_token（如追击开启新行动），本体命中的去重键
            # 必须用冻结值，否则会被中途新增的令牌误判为"同行动"
            hit_token = self.action_token
            for effect in skill.effects:
                if target.is_dead:
                    break  # 目标已死亡离场，跳过后续段
                # 出手前钩子：让"本次伤害时触发"的自身增益吃到本次伤害
                self._dispatch_before_damage(
                    char, skill.skill_type, target, log, hit_token
                )
                damage, breakdown = self._calc_skill_damage(
                    char, effect, target, None, skill.skill_type, secondary_type
                )
                log.damages.append(damage)
                log.total_damage += damage
                log.damage_records.append(
                    DamageRecord(
                        value=damage,
                        skill_type=skill.skill_type,
                        damage_type=effect.damage_type,
                        element=effect.element or char.element,
                        target_id=target.unit_id,
                        secondary_skill_type=secondary_type,
                        breakdown=breakdown,
                    )
                )
                self.total_damage += damage
                # 扣血：HP 归零则死亡离场
                self._apply_enemy_hp_damage(target, damage)

                if target.is_dead:
                    continue  # 目标死亡，跳过削韧/击破与命中钩子

                # 削韧
                if effect.toughness_damage > 0:
                    broken = target.reduce_toughness(
                        effect.toughness_damage, effect.element or char.element
                    )
                    if broken:
                        log.enemy_broken = True
                        break_dmg, break_breakdown = self._calc_break_damage(char, target)
                        log.damages.append(break_dmg)
                        log.total_damage += break_dmg
                        log.damage_records.append(
                            DamageRecord(
                                value=break_dmg,
                                skill_type=skill.skill_type,
                                damage_type=DamageType.BREAK,
                                element=char.element,
                                target_id=target.unit_id,
                                secondary_skill_type=secondary_type,
                                breakdown=break_breakdown,
                            )
                        )
                        self.total_damage += break_dmg
                        self._apply_enemy_hp_damage(target, break_dmg)

                if target.is_dead:
                    continue  # 击破伤害击杀目标，跳过命中钩子

                # buff 触发（攻击命中）
                char.buff_mgr.tick_attack()
                target.buff_mgr.tick_attack()

                # 攻击命中钩子（模块在此判定天赋追加攻击等）
                # 传冻结的 hit_token：分发循环内模块 begin_new_action 修改
                # sim.action_token 不影响本次命中的去重键
                for module in self.char_modules.values():
                    self._dispatch_hook(
                        module, "on_attack_hit",
                        self, char, skill, target, effect, damage, log, hit_token,
                    )
                lc_module = self.lightcone_modules.get(char.unit_id)
                if lc_module is not None:
                    self._dispatch_lightcone_hook(
                        lc_module, "on_attack_hit",
                        self, char, char, skill.skill_type,
                        target, damage, log, hit_token,
                    )
                for relic_module in self.relic_modules.get(char.unit_id, []):
                    self._dispatch_relic_hook(
                        relic_module, "on_attack_hit",
                        self, char, char, skill.skill_type,
                        target, damage, log, hit_token,
                    )

        # NEXT_ATTACK 类型 buff 失效
        char.buff_mgr.tick_attack()

        # 技能结算钩子（模块在此触发终结技强化链等；其创建的追加攻击日志排在本日志之后）
        for module in self.char_modules.values():
            self._dispatch_hook(module, "on_skill_end", self, char, skill, action, target, log)
        lc_module = self.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            self._dispatch_lightcone_hook(
                lc_module, "on_skill_end", self, char, skill, action, target, log,
            )
        for relic_module in self.relic_modules.get(char.unit_id, []):
            self._dispatch_relic_hook(
                relic_module, "on_skill_end", self, char, skill, action, target, log,
            )

        # 技能收尾钩子（在所有模块 on_skill_end 之后分发，顺序无关）：
        # 供"行动完全结束"才结算的效果使用（如缇宝结界附加伤害取被攻击目标中生命最高者）
        for module in self.char_modules.values():
            self._dispatch_hook(module, "on_post_skill", self, char, skill, action, target, log)
        lc_module = self.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            self._dispatch_lightcone_hook(
                lc_module, "on_post_skill", self, char, skill, action, target, log,
            )
        for relic_module in self.relic_modules.get(char.unit_id, []):
            self._dispatch_relic_hook(
                relic_module, "on_post_skill", self, char, skill, action, target, log,
            )

        if is_turn:
            # 主伤害 + 追击链已结算完毕 → 结束回合；
            # 若该技能配置了动画时长（交互模式），改为入队动画、延迟回合结束，
            # 动画播放期间可插入终结技（见 AnimationWindow / finish_animation）。
            self._end_turn_or_open_window(char, skill, log)
        else:
            # 插入的终结技：动画追加到队尾（伤害已立即结算）
            self._enqueue_ult_animation(char, skill, log)
        # 本次行动没有动画待播（未开动画 / 时长 0）：暂存能量立即到账
        self._flush_energy_if_idle()

        return log

    def _roll_crit(self, stats: FinalStats, damage_type: DamageType) -> bool:
        """显式暴击判定（固定种子随机流，可复现）。

        常规/欢愉伤害可暴击；击破/超击破/持续/真实伤害不暴击。
        """
        if damage_type not in (DamageType.NORMAL, DamageType.ELATION):
            return False
        rate = max(0.0, min(1.0, stats.crit_rate))
        if rate <= 0:
            return False
        return self._crit_rng.random() < rate

    def _calc_skill_damage(
        self,
        char: CharacterUnit,
        effect: SkillEffect,
        target: EnemyState,
        stats: FinalStats | None = None,
        skill_type: SkillType | None = None,
        secondary_skill_type: SkillType | None = None,
    ) -> tuple[float, DamageBreakdown]:
        """计算技能单段伤害。stats 为属性快照（None 用当前面板）。

        Args:
            skill_type: 本次伤害的技能类型（决定是否计入追加攻击增伤）
            secondary_skill_type: 同时属于的第二种技能类型（如千冶 E2 下
                终结技伤害被视为追加攻击）：为 FOLLOW_UP 时与技能类型为
                FOLLOW_UP 等效，同样计入追加攻击增伤 / 追加暴伤

        Returns: (伤害, 各乘区数值)
        """
        if stats is None:
            stats = char.final_stats()
        element = effect.element or char.element
        is_weakness = element in target.weakness_elements

        # 基础值 = 攻击力 × 倍率（或生命/防御/固定值）
        # 同时记录构成，供「伤害明细」把"面板数值"与"倍率"拆开显示
        if effect.fixed_base_value is not None:
            base_stat_label = "固定值"
            base_stat_value = effect.fixed_base_value
            base_multiplier = 1.0
            base_value = effect.fixed_base_value
        elif effect.base_stat == "hp":
            base_stat_label = "生命上限"
            base_stat_value = stats.hp
            base_multiplier = effect.multiplier
            base_value = stats.hp * effect.multiplier
        elif effect.base_stat == "def":
            base_stat_label = "防御力"
            base_stat_value = stats.defense
            base_multiplier = effect.multiplier
            base_value = stats.defense * effect.multiplier
        else:
            base_stat_label = "攻击力"
            base_stat_value = stats.atk
            base_multiplier = effect.multiplier
            base_value = stats.atk * effect.multiplier

        # 防御上下文（减防来自角色模块写入的 target.def_reduce）
        def_ctx = DefenseContext(
            attacker_level=char.level,
            defender_level=target.level,
            defender_defense=0,  # 角色攻击敌人：防御乘区仅由敌方等级决定
            def_reduce=target.def_reduce,
        )

        # 减伤列表（来自目标 buff）
        damage_reductions: list[float] = []
        # 此处可从 target.buff_mgr 提取减伤 buff

        # 分属性增伤 + 追加攻击增伤（遗器套装 / 星魂"视为追加攻击"等）。
        # 主类型为追加攻击，或额外视为追加攻击（secondary）时都计入。
        is_follow_up = (
            skill_type == SkillType.FOLLOW_UP
            or secondary_skill_type == SkillType.FOLLOW_UP
        )
        extra_dmg_bonus = stats.elemental_dmg_bonus.get(element, 0.0)
        if is_follow_up:
            extra_dmg_bonus += stats.follow_up_dmg_bonus

        ctx = DamageContext(
            damage_type=effect.damage_type,
            element=element,
            base_value=base_value,
            attacker_stats=stats,
            is_weakness=is_weakness,
            is_broken=target.is_broken,
            resistance=target.resistance.get(element),
            # 全属性抗性穿透（来自角色 buff，如缇宝【神启】）
            res_pen=stats.res_pen,
            # 面板增伤已由 attacker_stats.dmg_bonus 带入，此处为技能/属性额外增伤
            dmg_bonus=extra_dmg_bonus,
            # 易伤取自目标（模块增量式维护，如千冶【煞火缠身】受伤+30%）
            vulnerability=target.vulnerability,
            damage_reductions=damage_reductions,
            defense_ctx=def_ctx,
            is_crit=self._roll_crit(stats, effect.damage_type),  # 固定种子显式暴击判定
            crit_rate=stats.crit_rate,
            # 目标“受到暴击伤害提高”已接到 crit_dmg 字段（当前 is_crit=False，供未来暴击结算）
            crit_dmg=stats.crit_dmg
            + target.crit_dmg_taken
            + target.crit_dmg_taken_by_unit.get(char.unit_id, 0.0)
            + (stats.follow_up_crit_dmg_bonus if is_follow_up else 0.0),
            break_effect=stats.break_effect,
            toughness_max=target.max_toughness,
            actual_toughness_reduced=effect.toughness_damage,
        )
        breakdown = damage_breakdown(ctx)
        # 基础值构成：面板数值（攻击力/生命上限/防御力）× 倍率，拆开展示用
        breakdown.base_stat_label = base_stat_label
        breakdown.base_stat_value = base_stat_value
        breakdown.base_multiplier = base_multiplier
        return breakdown.final, breakdown

    def _calc_break_damage(
        self, char: CharacterUnit, target: EnemyState
    ) -> tuple[float, DamageBreakdown]:
        """计算击破伤害（韧性归零时触发）。

        Returns: (伤害, 各乘区数值)
        """
        stats = char.final_stats()
        def_ctx = DefenseContext(
            attacker_level=char.level,
            defender_level=target.level,
            def_reduce=target.def_reduce,
        )
        ctx = DamageContext(
            damage_type=DamageType.BREAK,
            element=char.element,
            base_value=0,
            attacker_stats=stats,
            is_weakness=True,
            is_broken=True,
            break_effect=stats.break_effect,
            toughness_max=target.max_toughness,
            defense_ctx=def_ctx,
        )
        breakdown = damage_breakdown(ctx)
        return breakdown.final, breakdown

    # ── 角色技能模块（事件钩子分发）─────────────────────────

    def _init_char_modules(self) -> None:
        """按 char.char_id 查注册表实例化角色技能模块并触发战斗开始钩子。"""
        # 延迟导入：characters 包导入 ashveil 触发注册，避免模块加载时循环依赖
        from .characters import get_module_cls

        self.char_modules = {}
        for char in self.characters:
            if not char.char_id:
                continue
            cls = get_module_cls(char.char_id)
            if cls is None:
                continue
            self.char_modules[char.unit_id] = cls()
        # 两阶段进战：
        # 1. 所有角色先执行 on_battle_start_setup（光环/常驻/治疗/能量）
        # 2. 再执行 on_battle_start（秘技伤害等进战动作）
        # 这样无论队伍站位如何，秘技都能吃到全队进战 buff。
        for char in self.characters:
            module = self.char_modules.get(char.unit_id)
            if module is not None:
                self._dispatch_hook(module, "on_battle_start_setup", self, char)
        for char in self.characters:
            module = self.char_modules.get(char.unit_id)
            if module is not None:
                self._dispatch_hook(module, "on_battle_start", self, char)

    def _init_lightcone_modules(self) -> None:
        """按角色装备的光锥 ID 实例化光锥效果模块并触发战斗开始钩子。"""
        from .lightcones import get_module_cls as get_lightcone_module_cls

        self.lightcone_modules = {}
        for char in self.characters:
            if not char.lightcone_id:
                continue
            cls = get_lightcone_module_cls(char.lightcone_id)
            if cls is None:
                continue
            module = cls()
            self.lightcone_modules[char.unit_id] = module
            self._dispatch_lightcone_hook(module, "on_battle_start", self, char)

    def _dispatch_lightcone_hook(self, module: Any, hook: str, *args: Any) -> Any:
        """分发光锥效果钩子。"""
        fn = getattr(module, hook, None)
        if not callable(fn):
            return None
        return fn(*args)

    def _init_relic_modules(self) -> None:
        """按角色装备的遗器套装 ID 实例化套装模块。"""
        from .relics import get_module_cls as get_relic_module_cls

        self.relic_modules = {}
        for char in self.characters:
            modules: list[Any] = []
            for set_id, count in char.relic_set_counts.items():
                if count < 2:
                    continue
                cls = get_relic_module_cls(str(set_id))
                if cls is None:
                    continue
                module = cls()
                modules.append(module)
                self._dispatch_relic_hook(module, "on_battle_start", self, char)
            if modules:
                self.relic_modules[char.unit_id] = modules

    def _dispatch_relic_hook(self, module: Any, hook: str, *args: Any) -> Any:
        """分发遗器套装效果钩子。"""
        fn = getattr(module, hook, None)
        if not callable(fn):
            return None
        return fn(*args)

    def _module_for(self, char: CharacterUnit) -> CharacterModule | None:
        """按单位 ID 取角色模块实例。"""
        return self.char_modules.get(char.unit_id)

    def _dispatch_hook(self, module: CharacterModule, hook: str, *args: Any) -> Any:
        """分发事件钩子（模块未实现则跳过），返回钩子返回值（无实现返回 None）。"""
        fn = getattr(module, hook, None)
        if callable(fn):
            return fn(*args)
        return None

    def _dispatch_before_damage(
        self,
        attacker: CharacterUnit,
        skill_type: SkillType,
        target: EnemyState,
        log: ActionLog | None,
        action_token: int,
    ) -> None:
        """本次伤害结算前分发"出手前"钩子（光锥 / 遗器模块）。

        用于"每次造成伤害时"类自身增益：先落增益、再算本次伤害，
        使本次伤害也能吃到（如大公 4 件套的攻击力层数）。
        """
        lc_module = self.lightcone_modules.get(attacker.unit_id)
        if lc_module is not None:
            self._dispatch_lightcone_hook(
                lc_module, "on_before_damage",
                self, attacker, attacker, skill_type, target, log, action_token,
            )
        for relic_module in self.relic_modules.get(attacker.unit_id, []):
            self._dispatch_relic_hook(
                relic_module, "on_before_damage",
                self, attacker, attacker, skill_type, target, log, action_token,
            )


    def flush_extra_action(
        self,
        char: CharacterUnit,
        log: ActionLog | None,
        token: int | None = None,
    ) -> None:
        """一次"独立行动"（追加攻击 / 忆灵技等）结算完毕。

        这类行动不经过 `_resolve_skill`，因此没有 `on_post_skill`；
        需要"攻击后触发"的效果（如缇宝结界的附加伤害）在这里结算。

        Args:
            token: 该独立行动的行动令牌（默认取当前 `action_token`）；
                模块据此只结算这一次行动的附加伤害，不影响进行中的主行动。
        """
        action_token = self.action_token if token is None else token
        for module in self.char_modules.values():
            self._dispatch_hook(
                module, "on_extra_action_end", self, char, log, action_token
            )

    # ── 模块可用的公共 API ─────────────────────────────────

    def deal_damage(
        self,
        attacker: CharacterUnit,
        target: EnemyState,
        effect: SkillEffect,
        *,
        skill_type: SkillType = SkillType.FOLLOW_UP,
        secondary_skill_type: SkillType | None = None,
        log: ActionLog | None = None,
        is_attack: bool = True,
        action_token: int | None = None,
        stats: FinalStats | None = None,
    ) -> float:
        """公共打伤害入口（角色模块用）。

        复用技能伤害/击破伤害结算路径，记录 DamageRecord（技能类型×伤害类型），
        累加 log 与本模拟器总伤害，并触发 on_attack_hit 钩子（含击破结算后）。

        Args:
            attacker: 攻击角色
            target: 目标敌人
            effect: 伤害效果段（倍率/削韧/属性）
            skill_type: 本次伤害的技能类型（默认追加攻击）
            secondary_skill_type: 同时属于的第二种技能类型
                （如千冶天赋触发的战技：主类型追加攻击，同时是战技；
                为 FOLLOW_UP 时本次伤害也计入追加攻击增伤 / 追加暴伤）
            log: 要写入的日志（模块自建日志时传入；None 则不记录日志）
            is_attack: 本次伤害是否算作一次"攻击命中"。False=非攻击伤害
                （如缇宝结界附加伤害）：不触发 on_attack_hit 钩子与
                NEXT_ATTACK buff tick——"攻击后"系效果（不死途天赋、
                千冶充能等）不应被附加伤害触发（附加伤害 ≠ 攻击）
            action_token: 命中去重令牌；None 用当前 action_token。
                "全体/随机/相邻"等同一行动的多段伤害应传冻结的
                self.frozen_action_token，保证按"行动"粒度去重。
            stats: 属性快照（None 用当前面板）。延迟结算的伤害（如缇宝结界
                附加伤害）应传命中时的属性快照，避免吃到行动中段新增的 buff。
        """
        # 出手前钩子：让"本次伤害时触发"的自身增益（如大公 4 件套的攻击力层数）
        # 也能吃到本次伤害
        token = self.action_token if action_token is None else action_token
        if is_attack:
            self._dispatch_before_damage(attacker, skill_type, target, log, token)
        damage, breakdown = self._calc_skill_damage(
            attacker, effect, target, stats, skill_type, secondary_skill_type
        )

        if log is not None:
            log.damages.append(damage)
            log.total_damage += damage
            log.damage_records.append(
                DamageRecord(
                    value=damage,
                    skill_type=skill_type,
                    damage_type=effect.damage_type,
                    element=effect.element or attacker.element,
                    target_id=target.unit_id,
                    secondary_skill_type=secondary_skill_type,
                    breakdown=breakdown,
                )
            )
        self.total_damage += damage
        # 扣血：HP 归零则死亡离场
        self._apply_enemy_hp_damage(target, damage)

        # 削韧与击破（目标存活时才结算）
        if not target.is_dead and effect.toughness_damage > 0:
            broken = target.reduce_toughness(
                effect.toughness_damage, effect.element or attacker.element
            )
            if broken:
                log_damage = log if log is not None else None
                break_dmg, break_breakdown = self._calc_break_damage(attacker, target)
                if log_damage is not None:
                    log_damage.damages.append(break_dmg)
                    log_damage.total_damage += break_dmg
                    log_damage.damage_records.append(
                        DamageRecord(
                            value=break_dmg,
                            skill_type=skill_type,
                            damage_type=DamageType.BREAK,
                            element=attacker.element,
                            target_id=target.unit_id,
                            breakdown=break_breakdown,
                        )
                    )
                    log_damage.enemy_broken = True
                self.total_damage += break_dmg
                self._apply_enemy_hp_damage(target, break_dmg)

        # 攻击命中钩子（模块可响应，如天赋追加攻击判定；skill 非模块发起时为 None）
        # 追加攻击等独立行动使用当前 action_token（begin_new_action 已生效）
        if is_attack and not target.is_dead:
            attacker.buff_mgr.tick_attack()
            target.buff_mgr.tick_attack()
            for module in self.char_modules.values():
                self._dispatch_hook(
                    module, "on_attack_hit",
                    self, attacker, None, target, effect, damage, log, token,
                )
            lc_module = self.lightcone_modules.get(attacker.unit_id)
            if lc_module is not None:
                self._dispatch_lightcone_hook(
                    lc_module, "on_attack_hit",
                    self, attacker, attacker, skill_type,
                    target, damage, log, token,
                )
            for relic_module in self.relic_modules.get(attacker.unit_id, []):
                self._dispatch_relic_hook(
                    relic_module, "on_attack_hit",
                    self, attacker, attacker, skill_type,
                    target, damage, log, token,
                )

        return damage

    def deal_true_damage(
        self,
        attacker: CharacterUnit,
        target: EnemyState,
        amount: float,
        *,
        skill_type: SkillType = SkillType.ADDED,
        log: ActionLog | None = None,
    ) -> float:
        """真实伤害：无视防御/抗性/增伤/暴击，只按传入值扣血。

        不触发攻击命中钩子（真实伤害不是“攻击”），不削韧、不击破。
        """
        damage = max(0.0, amount)
        if log is not None:
            breakdown = DamageBreakdown(
                damage_type=DamageType.TRUE,
                element=attacker.element,
                base_value=amount,
                final=damage,
            )
            log.damages.append(damage)
            log.total_damage += damage
            log.damage_records.append(
                DamageRecord(
                    value=damage,
                    skill_type=skill_type,
                    damage_type=DamageType.TRUE,
                    element=attacker.element,
                    target_id=target.unit_id,
                    breakdown=breakdown,
                )
            )
        self.total_damage += damage
        self._apply_enemy_hp_damage(target, damage)
        return damage

    def heal(
        self,
        healer: CharacterUnit,
        target: CharacterUnit,
        amount: float,
        *,
        source: str = "skill",
        extra_heal_bonus: float = 0.0,
    ) -> tuple[float, float]:
        """角色治疗：返回 (实际治疗量, 计入累计治疗的原始治疗量)。

        治疗乘区 = 1 + 治疗者 outgoing_heal + 受治疗者 incoming_heal + extra_heal_bonus；
        `extra_heal_bonus` 供"临时治疗量提高"类效果使用（如风堇【暴风停歇】按超速点数提升），
        与面板的治疗量加成 / 受治疗加成 **同乘区加算**，不单独乘算。
        实际治疗钳制到受治疗者当前生命缺口；溢出部分计入累计治疗。
        """
        raw = max(0.0, amount) * (
            1.0 + healer.final_stats().outgoing_heal
            + target.final_stats().incoming_heal
            + extra_heal_bonus
        )
        missing = max(0.0, target.final_stats().hp - target.current_hp)
        actual = min(raw, missing)
        target.current_hp = max(0.0, min(target.final_stats().hp, target.current_hp + actual))
        # 通知治疗者穿戴的遗器套装
        for relic_module in self.relic_modules.get(healer.unit_id, []):
            self._dispatch_relic_hook(
                relic_module, "on_heal",
                self, healer, healer, target, amount, raw, actual, source,
            )
        return actual, raw

    def make_follow_up_log(
        self,
        actor: CharacterUnit,
        target: EnemyState,
        *,
        notes: str = "",
        action_type: str = "follow_up",
    ) -> ActionLog:
        """创建行动日志（不推进队列、不管理回合）。

        默认 action_type="follow_up"（追加攻击）；秘技等进战效果可传其他类型。
        av=0（无行动消耗），记录当前 SP/能量快照。
        """
        log = ActionLog(
            av=0,
            total_av=self.total_av,
            actor_id=actor.unit_id,
            actor_name=actor.name,
            action_type=action_type,
            target_id=target.unit_id,
            sp_after=self.sp.current,
            energy_after=actor.energy,
            notes=notes,
        )
        self.logs.append(log)
        # 追击攻击 / 忆灵技 / 秘技也各占一段动画（排队等本技能动画播完）
        self.queue_extra_anim(actor, action_type, len(self.logs) - 1)
        return log

    def defer_energy(
        self,
        char: CharacterUnit,
        amount: float,
        *,
        fixed: bool = False,
        log: ActionLog | None = None,
    ) -> None:
        """暂存能量，等本次行动的动画开始时发放。

        技能自身回能（普攻 20 / 战技 30 / 追击 5 / 召唤回能等）与"攻击动画中
        回能"的效果（缇宝 A4、光锥 23038、不死途天赋）都走这里：模块在
        `on_attack_hit` / 追击结算里 defer，本次行动的动画链就绪（开始播放）
        时由 `_apply_pending_energy()` 统一 `recover_energy`；没有动画时在
        行动结算末尾立即发放。

        Args:
            char: 回能对象
            amount: 能量数量
            fixed: True = 固定值（不吃能量恢复效率），与 `recover_energy` 一致
            log: 该回能所属的日志（发放后同步刷新其 `energy_after`；留空不改日志）
        """
        if amount <= 0:
            return
        log_index = None
        if log is not None:
            log_index = next((i for i, item in enumerate(self.logs) if item is log), None)
        self._pending_energy.append((char.unit_id, float(amount), bool(fixed), log_index))

    def _settle_energy(self, credits: list[tuple[str, float, bool, int | None]]) -> None:
        """发放一批能量并刷新对应日志的能量快照。"""
        if not credits:
            return
        # 记录"该回能对象从哪条日志开始需要刷新"（取最小下标）
        base: dict[str, int] = {}
        for unit_id, amount, fixed, log_index in credits:
            char = self._get_character(unit_id)
            if char is None:
                continue
            self.recover_energy(char, amount, fixed=fixed)
            if log_index is not None and log_index >= 0:
                base[unit_id] = min(base.get(unit_id, log_index), log_index)
        # 刷新该角色在这条日志及之后的能量快照：
        # 回能可能挂在"触发攻击"的日志上，而它自己的追击日志更晚创建
        for unit_id, start in base.items():
            char = self._get_character(unit_id)
            if char is None:
                continue
            for index in range(start, len(self.logs)):
                if self.logs[index].actor_id == unit_id:
                    self.logs[index].energy_after = char.energy

    def _apply_pending_energy(self) -> None:
        """立即发放所有暂存能量（幂等：发完即清空）。"""
        if not self._pending_energy:
            return
        pending, self._pending_energy = self._pending_energy, []
        self._settle_energy(pending)

    def _start_energy_credits(self, window: AnimationWindow) -> None:
        """动画段真正开始播放：发放挂在它上面的延迟回能。"""
        if not window.energy_credits:
            return
        credits, window.energy_credits = window.energy_credits, []
        self._settle_energy(credits)

    def flush_pending_energy(self) -> None:
        """立即发放暂存的延迟回能。

        交互模式下由模拟器在「动画开始播放 / 本次行动没有动画」自动调用；
        直接调用 `deal_damage` 或模块钩子的场景（如单元测试）可手动调用。
        """
        self._apply_pending_energy()

    def _flush_energy_if_idle(self) -> None:
        """没有动画待播时立即发放暂存能量（有动画时由动画开始那一刻发放）。"""
        if not self.is_anim_playing:
            self._apply_pending_energy()

    def _begin_turn(self, char: CharacterUnit) -> None:
        """回合开始结算（每个回合只执行一次）。

        内容：`buff_mgr.begin_turn()` + `tick_turn_start()`（持续回合 -1）+
        `on_turn_start` 钩子（模块自身的回合计时）。

        交互模式下在「推进到该行动者」时就执行（`advance_av()`），所以玩家还没
        选技能就能看到【神启】【雨过天晴】等剩余回合已减少；`run()` / 直接
        `step()` 时由 `_character_act()` 兜底触发，行为与旧版一致。
        """
        if self._turn_started_unit == char.unit_id:
            return
        self._turn_started_unit = char.unit_id
        char.buff_mgr.begin_turn()
        char.buff_mgr.tick_turn_start()
        for module in self.char_modules.values():
            self._dispatch_hook(module, "on_turn_start", self, char)
        lc_module = self.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            self._dispatch_lightcone_hook(lc_module, "on_turn_start", self, char)
        for relic_module in self.relic_modules.get(char.unit_id, []):
            self._dispatch_relic_hook(relic_module, "on_turn_start", self, char)

    def advance_av(self) -> float:
        """交互模式：手动推进时间到下一个行动者的位置（如 200 → 250）。

        幂等：已推进到当前行动者时再次调用不重复推进。
        角色释放普攻/战技后时间停在该行动者位置（行动后插队 = 该位置），
        按推进键后才轮到下个行动者（轮到时插队 = 新位置）。

        Returns: 本次推进的 AV（未推进返回 0）
        """
        if not self.action_queue.entries:
            return 0.0
        actor = self.action_queue.next_actor()
        if self.pending_av_actor == actor.unit_id:
            return 0.0  # 已推进到该行动者
        self.total_av += actor.current_av
        self.pending_av_actor = actor.unit_id
        # 轮到角色：立即执行「回合开始」结算（buff 剩余回合 -1、on_turn_start 钩子），
        # 这样玩家还没按 Q/E 就能看到【神启】【雨过天晴】等已减少一回合。
        # 自动单位（怪物 / 阿哈 / 倒计时 / 敌方攻击）没有回合开始结算。
        if not self.is_auto_unit(actor):
            char = self._get_character(actor.unit_id)
            if char is not None:
                self._begin_turn(char)
        return actor.current_av

    def begin_new_action(self) -> None:
        """模块主动开启新行动（行动令牌 +1）。

        用于把后续命中标记为独立行动（如千冶天赋额外施放的战技
        "视为追加攻击"，是一次新的攻击行动，触发天赋充能计数）。
        """
        self.action_token += 1

    # ── 技能动画窗口（交互模拟）──────────────────────

    @property
    def is_anim_playing(self) -> bool:
        """当前是否有技能动画在播放（动画链非空）。"""
        return bool(self.anim_queue)

    def anim_time_for(self, skill: Skill) -> float:
        """技能的动画播放时长（秒）。

        优先级：技能自带 ``Skill.anim_time`` → 按技能类型的全局配置
        ``anim_times`` → 0（无动画，不入队）。
        """
        if skill.anim_time is not None:
            return max(0.0, float(skill.anim_time))
        key = skill.skill_type.name.lower()
        return max(0.0, float(self.anim_times.get(key, 0.0)))

    def _end_turn(self, char: CharacterUnit) -> None:
        """回合结束结算：buff 到期 tick + on_turn_end 钩子 + 行动队列推进。

        注：动画机制调整后，这一步在「主伤害 + 追击链（on_skill_end /
        on_post_skill）」之后执行；有动画链时被延迟到整条链播完。
        """
        char.buff_mgr.tick_turn_end()
        char.buff_mgr.end_turn()
        self._apply_pending_energy()  # 兜底：动画开始时就已发放，这里清掉残留
        self._turn_started_unit = None  # 下一个回合重新执行「回合开始」结算
        # 时间停在本次行动位置：要按推进才轮到下个行动者（即使队列里还是同一个人）
        self.pending_av_actor = None
        lc_module = self.lightcone_modules.get(char.unit_id)
        if lc_module is not None:
            self._dispatch_lightcone_hook(lc_module, "on_turn_end", self, char)
        for relic_module in self.relic_modules.get(char.unit_id, []):
            self._dispatch_relic_hook(relic_module, "on_turn_end", self, char)
        self.action_queue.advance()

    def _end_turn_or_open_window(
        self,
        char: CharacterUnit,
        skill: Skill,
        log: ActionLog | None = None,
    ) -> None:
        """行动结算完毕：按动画时长决定「立即结束回合」还是「入队延迟结束」。

        主行动动画 ``defers_turn=True``：整条动画链播完后才执行回合结束结算。
        本行动内产生的追击 / 忆灵 / 秘技动画（``_pending_anims``）排在主行动动画之后。
        """
        duration = self.anim_time_for(skill) if self.anim_enabled else 0.0
        if duration > 0 or self._pending_anims:
            self.anim_insertions = 0
            start = len(self.anim_queue)
            if duration > 0:
                self.anim_queue.append(AnimationWindow(
                    unit_id=char.unit_id,
                    actor_name=char.name,
                    skill_type=skill.skill_type.name.lower(),
                    skill_name=skill.name,
                    duration=duration,
                    remaining=duration,
                    defers_turn=True,
                    log_index=self._log_index_of(log),
                ))
            self._flush_pending_anims()
            # 本次行动的回能按"所属攻击日志"挂到对应动画段上，该段开始播放时才到账
            self._attach_energy_credits(start)
            self._deferred_turn_unit = char.unit_id
            return
        self._end_turn(char)

    def _log_index_of(self, log: ActionLog | None) -> int:
        """日志在 `self.logs` 中的下标（按对象标识查找；找不到返回 -1）。"""
        if log is None:
            return -1
        return next((i for i, item in enumerate(self.logs) if item is log), -1)

    def _attach_energy_credits(self, start_index: int) -> None:
        """把暂存能量挂到本次行动新增的动画段上。

        归属规则：按 `defer_energy(..., log=...)` 的日志找到对应动画段
        （主行动段 / 追击段 / 终结技段各自独立）；找不到对应段（如天赋、
        召唤没有日志）则挂到本次行动的第一段。

        某段已经在播放（是队首）时立即发放；否则等它成为队首
        （`finish_animation` 播完前一段）时再发放。
        """
        if not self._pending_energy:
            return
        new_segments = self.anim_queue[start_index:]
        if not new_segments:
            return  # 没有新动画段：留给 _flush_energy_if_idle 处理
        fallback = new_segments[0]
        by_log = {
            window.log_index: window
            for window in new_segments
            if window.log_index >= 0
        }
        for unit_id, amount, fixed, log_index in self._pending_energy:
            target = by_log.get(log_index) if log_index is not None else None
            (target or fallback).energy_credits.append(
                (unit_id, amount, fixed, log_index)
            )
        self._pending_energy = []
        head = self.anim_queue[0] if self.anim_queue else None
        if head is not None and any(head is window for window in new_segments):
            self._start_energy_credits(head)

    def queue_extra_anim(self, actor: CharacterUnit, action_type: str, log_index: int) -> None:
        """把「追击攻击 / 忆灵技 / 秘技」的日志登记为一段待播动画。

        由 ``make_follow_up_log()`` 自动调用；动画段先暂存，等本技能自己的动画段
        入队后再追加（保证「主行动 → 追击链 → 插队终结技」的播放顺序）。
        """
        if not self.anim_enabled:
            return
        kind = _EXTRA_ANIM_KINDS.get(action_type)
        if kind is None:
            return
        key, label = kind
        duration = max(0.0, float(self.anim_times.get(key, 0.0)))
        if duration <= 0:
            return
        self._pending_anims.append(AnimationWindow(
            unit_id=actor.unit_id,
            actor_name=actor.name,
            skill_type=key,
            skill_name=label,
            duration=duration,
            remaining=duration,
            defers_turn=False,
            log_index=log_index,
        ))

    def _flush_pending_anims(self) -> None:
        """把暂存的追击 / 忆灵 / 秘技动画按产生顺序追加到动画链队尾。"""
        if not self._pending_anims:
            return
        self.anim_queue.extend(self._pending_anims)
        self._pending_anims = []

    def _enqueue_ult_animation(
        self,
        char: CharacterUnit,
        skill: Skill,
        log: ActionLog | None = None,
    ) -> None:
        """插入的终结技：伤害已立即结算，把它的动画排到动画链队尾。

        FIFO 保证「插入顺序 = 播放顺序」：外层普攻/战技动画播完后才播终结技动画。
        """
        if not self.anim_enabled:
            return
        duration = self.anim_time_for(skill)
        start = len(self.anim_queue)
        if duration > 0:
            self.anim_insertions += 1
            self.anim_queue.append(AnimationWindow(
                unit_id=char.unit_id,
                actor_name=char.name,
                skill_type=skill.skill_type.name.lower(),
                skill_name=skill.name,
                duration=duration,
                remaining=duration,
                defers_turn=False,
                log_index=self._log_index_of(log),
            ))
        # 终结技自身触发的追击链动画排在它后面
        self._flush_pending_anims()
        # 回能按所属日志挂到对应动画段（终结技段 / 追击段），该段开播才到账
        self._attach_energy_credits(start)

    def finish_animation(self) -> bool:
        """结束队首那一段动画（播完或手动跳过）。

        动画链清空时才执行被延迟的回合结束结算。

        Returns: 是否确实结束了一段动画 / 结算了一次延迟回合（幂等）
        """
        if not self.anim_queue:
            return False
        self.anim_queue.pop(0)
        if self.anim_queue:
            # 下一段开始播放：发放挂在它上面的延迟回能
            self._start_energy_credits(self.anim_queue[0])
            return True
        # 整条动画链播完：兜底发放尚未结算的暂存能量，再执行延迟的回合结束
        self._apply_pending_energy()
        unit_id = self._deferred_turn_unit
        self._deferred_turn_unit = None
        if unit_id:
            char = self._get_character(unit_id)
            if char is not None:
                self._end_turn(char)
        return True

    def finish_all_animations(self) -> bool:
        """把整条动画链一次性播完（``step()`` / ``run()`` 的兜底入口）。"""
        closed = False
        while self.anim_queue:
            closed = self.finish_animation() or closed
        return closed

    def tick_animation(self, dt: float) -> bool:
        """按真实时间推进队首动画（界面 100ms 定时器调用）。

        Args:
            dt: 本次流逝的秒数

        Returns: 是否有动画段结束（结束时已进入下一段或执行回合结束结算）
        """
        window = self.anim_window
        if window is None:
            return False
        window.remaining -= max(0.0, float(dt))
        if window.remaining > 1e-9:
            return False
        self.finish_animation()
        return True

    def random_enemy(self) -> EnemyState | None:
        """确定性随机返回一名敌人（固定种子，多敌人随机单体目标用）。

        使用 setup() 重置的固定种子 RNG，保证同一 rng_seed 下结果可复现。
        """
        if not self.enemies:
            return None
        return self._rng.choice(self.enemies)

    def _apply_enemy_hp_damage(self, enemy: EnemyState, amount: float) -> bool:
        """对敌人造成伤害，HP 归零时死亡离场。返回是否本次造成死亡。"""
        if amount <= 0 or enemy.is_dead:
            return False
        enemy.current_hp = max(0.0, enemy.current_hp - amount)
        if enemy.current_hp <= 0:
            self._on_enemy_dead(enemy)
            return True
        return False

    def _on_enemy_dead(self, enemy: EnemyState) -> None:
        """敌人死亡离场：移出敌人列表与行动队列，通知模块清理引用。"""
        self.action_queue.remove(enemy.unit_id)
        if enemy in self.enemies:
            self.enemies.remove(enemy)
        for module in self.char_modules.values():
            self._dispatch_hook(module, "on_enemy_dead", self, enemy)
        for owner, lc_module in self.lightcone_modules.items():
            self._dispatch_lightcone_hook(lc_module, "on_enemy_dead", self, owner, enemy)
        for owner, relic_list in self.relic_modules.items():
            for relic_module in relic_list:
                self._dispatch_relic_hook(
                    relic_module, "on_enemy_dead", self, owner, enemy,
                )

    def recover_energy(self, char: CharacterUnit, amount: float, *, fixed: bool = False) -> float:
        """回复角色能量（钳制到能量上限），返回实际回复量。

        Args:
            amount: 回复量
            fixed: 固定回能（游戏描述带"固定"字样，如不死途天赋 8 点，
                   不受能量恢复效率影响）；普通回能 ×(1+energy_regen)
        """
        before = char.energy
        if fixed:
            actual = amount
        else:
            actual = amount * (1 + char.final_stats().energy_regen)
        if actual <= 0:
            return 0.0
        char.energy = min(char.base_stats.energy_max, char.energy + actual)
        # 溢出能量：超出上限的部分积攒到 overflow（启用时才有）
        if char.overflow_energy_max > 0:
            gained = char.energy - before
            overflow = min(char.overflow_energy_max, char.overflow_energy + actual - gained)
            char.overflow_energy = max(0.0, overflow)
        # 能量恢复至上限时，解除自身所有负面效果（千冶·百炼骨）
        if before < char.base_stats.energy_max and char.energy >= char.base_stats.energy_max:
            char.buff_mgr.remove_debuffs()
        return char.energy - before

    def _enemy_attack_act(self, entry: ActionEntry) -> None:
        """配置的敌方攻击（行动值推进到 total_av 时强制行动）。

        按配置对选中的每个目标角色造成伤害（扣血）并恢复能量。
        """
        atk = self._enemy_attack_map.get(entry.unit_id)
        if atk is None:
            self.action_queue.advance()
            self.action_queue.remove(entry.unit_id)
            return

        # 释放攻击的敌方目标
        source = (
            self.enemies[atk.source_enemy_index]
            if 0 <= atk.source_enemy_index < len(self.enemies)
            else (self.enemies[0] if self.enemies else None)
        )

        log = ActionLog(
            av=entry.current_av,
            total_av=self.total_av,
            actor_id=source.unit_id if source else entry.unit_id,
            actor_name=source.name if source else entry.name,
            action_type="enemy_attack",
            notes="",
        )
        self.logs.append(log)

        enemy_level = self.enemies[0].level if self.enemies else 80
        for idx in atk.target_indices:
            if not (0 <= idx < len(self.characters)):
                continue
            char = self.characters[idx]

            # 敌人攻击角色：伤害 = 攻击力 × 防御系数（属性固定物理，暂无影响）
            defense = char.final_stats().defense
            def_coeff = (10 * enemy_level + 200) / (10 * enemy_level + 200 + defense)
            damage = atk.attack * def_coeff
            # 我方受击减伤钩子（如千冶·千锻魂：结界期间受到伤害降低 50%）
            for module in self.char_modules.values():
                reduced = self._dispatch_hook(
                    module, "on_incoming_damage",
                    self, char, damage, source or entry, entry,
                )
                if isinstance(reduced, (int, float)):
                    damage = max(0.0, float(reduced))
            if damage > 0:
                char.current_hp = max(0.0, char.current_hp - damage)
                log.damages.append(damage)
                log.total_damage += damage
                log.damage_records.append(
                    DamageRecord(
                        value=damage,
                        skill_type=SkillType.NORMAL,
                        damage_type=DamageType.NORMAL,
                        element="Physical",
                        target_id=char.unit_id,
                    )
                )
                self.total_damage += damage
                # 我方受击钩子（供千冶 E6 等星魂效果使用）
                for module in self.char_modules.values():
                    self._dispatch_hook(
                        module, "on_damage_taken",
                        self, char, damage, source or entry, entry,
                    )
            # 恢复能量：走 recover_energy，普通回能享受能量恢复效率加成
            if atk.energy_recover:
                self.recover_energy(char, atk.energy_recover)
            log.energy_after = char.energy
            log.sp_after = self.sp.current

        # 配置式敌方攻击也视为一次敌方行动：光锥 debuff 回合计时
        if source is not None:
            for module in self.char_modules.values():
                self._dispatch_hook(module, "on_enemy_act", self, source, log)
            for owner, lc_module in self.lightcone_modules.items():
                self._dispatch_lightcone_hook(
                    lc_module, "on_enemy_act", self, owner, source, log,
                )
            for owner, relic_list in self.relic_modules.items():
                for relic_module in relic_list:
                    self._dispatch_relic_hook(
                        relic_module, "on_enemy_act", self, owner, source, log,
                    )

        self.action_queue.advance()
        self.action_queue.remove(entry.unit_id)

    def _monster_act(self, entry: ActionEntry) -> None:
        """怪物行动。"""
        enemy = self._get_enemy(entry.unit_id)
        if enemy is None:
            self.action_queue.advance()
            return

        # 怪物行动后恢复韧性（满血）
        if enemy.is_broken:
            enemy.recover_toughness()

        log = ActionLog(
            av=entry.current_av,
            total_av=self.total_av,
            actor_id=enemy.unit_id,
            actor_name=enemy.name,
            action_type="monster",
            notes="恢复韧性" if enemy.is_broken else "",
        )
        self.logs.append(log)

        # 怪物行动钩子（模块在此做敌方回合计时，如千冶【煞火缠身】剩余回合 -1）
        for module in self.char_modules.values():
            self._dispatch_hook(module, "on_enemy_act", self, enemy, log)
        for owner, lc_module in self.lightcone_modules.items():
            self._dispatch_lightcone_hook(lc_module, "on_enemy_act", self, owner, enemy, log)
        for owner, relic_list in self.relic_modules.items():
            for relic_module in relic_list:
                self._dispatch_relic_hook(
                    relic_module, "on_enemy_act", self, owner, enemy, log,
                )

        self.action_queue.advance()

    def _countdown_act(self, entry: ActionEntry) -> None:
        """倒计时行动：触发所属角色模块的 on_countdown（结界解除等）后移除。"""
        owner_id = self.countdown_units.get(entry.unit_id, "")
        owner = self._get_character(owner_id) if owner_id else None

        log = ActionLog(
            av=entry.current_av,
            total_av=self.total_av,
            actor_id=entry.unit_id,
            actor_name=entry.name,
            action_type="countdown",
            notes="结界解除" if owner is not None else "",
        )
        self.logs.append(log)

        if owner is not None:
            module = self._module_for(owner)
            self._dispatch_hook(module, "on_countdown", self, owner, log)

        self.action_queue.advance()
        self._remove_countdown(entry.unit_id)

    def _trigger_aha_moment(self) -> None:
        """触发阿哈时刻。"""
        self.aha_count += 1
        # 记录当前笑点数（用于好活当赏转化）
        laugh_before = sum(c.laugh_point for c in self.characters if c.is_elation)

        # 阿哈行动消耗的 AV（total_av 已在 run() 中累计）
        consumed = self.aha_entry.current_av if self.aha_entry else 0

        log = ActionLog(
            av=consumed,
            total_av=self.total_av,
            actor_id="__aha__",
            actor_name="阿哈",
            action_type="aha_moment",
            notes=f"笑点 {laugh_before}",
        )

        # 1. 解除我方所有欢愉角色的控制类负面状态（暂未实现控制类 buff）
        # 2. 各个欢愉角色按参演编号顺序释放欢愉技
        elation_chars = sorted(
            [c for c in self.characters if c.is_elation],
            key=lambda c: c.elation_skill_index,
        )
        for char in elation_chars:
            # 释放欢愉技（造成欢愉伤害）
            # 欢愉倍率字段待勘探，此处先用 1.0 占位
            target = self.enemies[0] if self.enemies else None
            if target:
                stats = char.final_stats()
                def_ctx = DefenseContext(
                    attacker_level=char.level,
                    defender_level=target.level,
                )
                ctx = DamageContext(
                    damage_type=DamageType.ELATION,
                    element=char.element,
                    base_value=ELATION_BASE_LEVEL_80,  # 80 级固定值
                    attacker_stats=stats,
                    is_weakness=char.element in target.weakness_elements,
                    is_broken=target.is_broken,
                    defense_ctx=def_ctx,
                    elation_multiplier=1.0,  # 待勘探
                    is_elation_skill=True,
                )
                dmg = calculate_damage(ctx)
                log.damages.append(dmg)
                log.total_damage += dmg
                self.total_damage += dmg
                self._apply_enemy_hp_damage(target, dmg)

        # 3. 清空笑点
        for char in self.characters:
            if char.is_elation:
                char.laugh_point = 0

        # 4. 阿哈时刻结束后：好活当赏 += 本次笑点数，笑点 = 欢愉角色数
        if laugh_before > 0:
            for char in elation_chars:
                char.buff_mgr.add(Buff(
                    id=f"good_joke_aha_{self.aha_count}_{char.unit_id}",
                    name="好活当赏",
                    stat="good_joke",
                    value=laugh_before,
                    duration_type=BuffDuration.TURNS_SELF_END,
                    duration_count=2,
                    source_unit=char.unit_id,
                    stack_rule=StackRule.STACK_ALWAYS,
                ))
        # 重新获得笑点
        self._grant_laugh_point(len(elation_chars))

        # 阿哈留在行动条上：用 advance() 正常推进 AV
        # （所有单位 AV 减去本次消耗值，阿哈 AV 重置）
        self.action_queue.advance()
        self.logs.append(log)
