"""忆灵面板对话框：查看风堇的忆灵（小伊卡）面板与忆灵技数据。

用法：
    panel = module.memosprite_panel(sim)   # 无在场忆灵时为 None
    MemospritePanelDialog(panel, parent).exec()
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.ui.theme import Colors


def _fmt(value: float, digits: int = 1) -> str:
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:.{digits}f}"


def panel_rows(panel: dict) -> list[tuple[str, str]]:
    """面板数据 → (键, 值) 行（按区块顺序）。"""
    hp = panel["hp"]
    max_hp = panel["max_hp"]
    hp_pct = (hp / max_hp * 100) if max_hp > 0 else 0.0
    rows: list[tuple[str, str]] = [
        ("忆灵", f"{panel['name']}（{panel['owner']}的忆灵 · {panel['element']}属性）"),
        ("生命上限", _fmt(max_hp, 0)),
        ("当前生命", f"{_fmt(hp, 0)}（{hp_pct:.1f}%）"),
        ("速度", "0（不进入行动序列，免疫负面效果）"),
    ]
    return rows


def damage_rows(panel: dict) -> list[tuple[str, str, str]]:
    """伤害面板行：(名称, 值, 说明)。"""
    rows = [
        ("忆灵技基础值", _fmt(panel["skill_base"], 1),
         f"累计治疗 {_fmt(panel['cumulative_healing'], 1)} × {panel['skill_ratio'] * 100:.0f}%"),
        ("增伤区", f"+{panel['dmg_bonus'] * 100:.1f}%",
         "风堇面板增伤 + 忆灵天赋增伤"),
        ("忆灵天赋增伤", f"+{panel['memo_dmg_bonus'] * 100:.1f}%",
         f"{panel['memo_bonus_stacks']}/{panel['talent_max_stacks']} 层"
         f"（每层 +{panel['talent_ratio'] * 100:.0f}%，剩余 {panel['memo_bonus_turns']} 回合）"),
        ("暴击率", f"{panel['crit_rate'] * 100:.1f}%", "继承风堇面板"),
        ("暴击伤害", f"{panel['crit_dmg'] * 100:.1f}%", "继承风堇面板"),
        ("全属性抗性穿透", f"{panel['res_pen'] * 100:.1f}%", "继承风堇面板"),
        ("【雨过天晴】", f"{panel['sunny_turns']}/{panel['sunny_limit']} 回合"
         if panel["sunny_turns"] > 0 else "未生效",
         "风堇终结技施加，期间小伊卡每次风堇技能后额外行动一次"),
    ]
    return rows


class MemospritePanelDialog(QDialog):
    """忆灵（小伊卡）面板对话框。"""

    def __init__(self, panel: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("忆灵面板 · 小伊卡")
        self.resize(620, 480)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel(
            f"{panel['name']} · {panel['owner']}的忆灵 · {panel['element']}属性"
        )
        title.setStyleSheet(
            f"color: {Colors.GOLD}; font-size: 13px; font-weight: 600;"
        )
        layout.addWidget(title)

        # 基础信息
        base_table = QTableWidget(0, 2)
        base_table.setHorizontalHeaderLabels(["项目", "数值"])
        base_table.verticalHeader().setVisible(False)
        base_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        base_table.setSelectionMode(QAbstractItemView.NoSelection)
        base_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        base_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        base_table.setAlternatingRowColors(True)
        base_table.verticalHeader().setDefaultSectionSize(26)
        base_table.setFixedHeight(26 * 4 + 28)
        rows = panel_rows(panel)
        base_table.setRowCount(len(rows))
        for i, (name, value) in enumerate(rows):
            base_table.setItem(i, 0, QTableWidgetItem(name))
            base_table.setItem(i, 1, QTableWidgetItem(value))
        layout.addWidget(base_table)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f"color: {Colors.BORDER};")
        layout.addWidget(sep)

        # 伤害面板
        dmg_table = QTableWidget(0, 3)
        dmg_table.setHorizontalHeaderLabels(["伤害项目", "数值", "说明"])
        dmg_table.verticalHeader().setVisible(False)
        dmg_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        dmg_table.setSelectionMode(QAbstractItemView.NoSelection)
        dmg_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        dmg_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        dmg_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        dmg_table.setAlternatingRowColors(True)
        dmg_table.verticalHeader().setDefaultSectionSize(26)
        drows = damage_rows(panel)
        dmg_table.setRowCount(len(drows))
        brush = QBrush(QColor(Colors.GOLD))
        for i, (name, value, desc) in enumerate(drows):
            name_item = QTableWidgetItem(name)
            value_item = QTableWidgetItem(value)
            value_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if name == "忆灵技基础值":
                name_item.setForeground(brush)
                value_item.setForeground(brush)
            dmg_table.setItem(i, 0, name_item)
            dmg_table.setItem(i, 1, value_item)
            dmg_table.setItem(i, 2, QTableWidgetItem(desc))
        layout.addWidget(dmg_table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
