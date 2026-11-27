"""伤害明细展开对话框：查看单段伤害的各乘区数值。

用法：
    dlg = DamageBreakdownDialog(log)   # log 为 ActionLog
    dlg.exec()

一次行动可能包含多段伤害（如战技 5 段 + 击破），顶部下拉框切换，下方表格
逐行列出该段的各乘区（基础值 / 增伤 / 易伤 / 减伤 / 抗性 / 防御 / 暴击 ...）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.core.damage import DamageBreakdown, DamageType
from src.core.simulator import ActionLog
from src.ui.theme import Colors

# 伤害类型 → 中文名
DAMAGE_TYPE_ZH = {
    DamageType.NORMAL: "常规伤害",
    DamageType.BREAK: "击破伤害",
    DamageType.SUPER_BREAK: "超击破伤害",
    DamageType.DOT: "持续伤害",
    DamageType.ELATION: "欢愉伤害",
    DamageType.TRUE: "真实伤害",
}


def _pct(value: float) -> str:
    """乘区数值 → 百分比文本（1.234 → "+23.4%"）。"""
    return f"{(value - 1) * 100:+.1f}%"


def _fmt(value: float) -> str:
    """数值格式化（大数取整、小数保留两位）。"""
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    if abs(value) >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}"


def breakdown_rows(b: DamageBreakdown) -> list[tuple[str, str, str]]:
    """把一段伤害的各乘区整理成 (名称, 数值, 说明) 行。"""
    rows: list[tuple[str, str, str]] = []

    # 基础值构成：面板数值（攻击力 / 生命上限 / 防御力）× 技能倍率，拆开显示
    if b.base_stat_label and b.damage_type != DamageType.BREAK \
            and b.damage_type != DamageType.SUPER_BREAK:
        if b.base_stat_label == "固定值":
            rows.append(("固定值", _fmt(b.base_stat_value), "技能固定基础值（不乘倍率）"))
        else:
            rows.append((b.base_stat_label, _fmt(b.base_stat_value),
                         "面板数值（含战斗中 buff）"))
            rows.append(("技能倍率", f"×{b.base_multiplier:.2f}",
                         f"{b.base_stat_label} × 倍率 = 基础值"))
            rows.append(("基础值", _fmt(b.base_value),
                         f"{b.base_stat_label} {_fmt(b.base_stat_value)} × "
                         f"{b.base_multiplier:.2f}"))
    else:
        rows.append(("基础值", _fmt(b.base_value), "攻击力 / 生命上限 / 防御力 × 倍率，或固定值"))

    if b.damage_type == DamageType.TRUE:
        rows.append(("真实伤害", "—", "无视防御 / 抗性 / 增伤 / 暴击，只取基础值"))
        rows.append(("最终伤害", _fmt(b.final), "单段真实伤害"))
        return rows

    if b.damage_type == DamageType.BREAK:
        rows.append(("击破基础值", _fmt(b.notes.get("break_base", 0.0)),
                     "3767.55 × (韧性上限 / 40 + 0.5)"))
        rows.append(("属性倍率", f"×{b.notes.get('element_multiplier', 1.0):.2f}",
                     "属性对应击破倍率"))
        rows.append(("韧性上限", _fmt(b.notes.get("toughness_max", 0.0)), "目标韧性上限"))
    if b.damage_type == DamageType.SUPER_BREAK:
        rows.append(("超击破基础值", _fmt(b.notes.get("break_base", 0.0)),
                     "3767.55 × 实际削韧值 / 10"))
        rows.append(("削韧值", _fmt(b.notes.get("toughness_reduced", 0.0)), "本次实际削韧"))
        rows.append(("超击破倍率", f"×{b.notes.get('super_break_multiplier', 1.0):.2f}", "技能/增益提供的超击破倍率"))

    rows.append(("特殊独立乘区", f"×{b.special_multiplier:.3f}", "易伤之外的特殊乘区（含属性/欢愉倍率等）"))

    if b.damage_type == DamageType.ELATION:
        rows.append(("欢愉基础倍率", f"×{b.elation_multiplier:.3f}", "欢愉伤害的基础倍率"))
        rows.append(("欢愉度区", f"×{b.elation_zone:.3f}", f"面板欢愉度 {_pct(b.elation_zone)}"))
        rows.append(("增笑区", f"×{b.laugh_bonus_zone:.3f}", f"面板增笑 {_pct(b.laugh_bonus_zone)}"))
        laugh_src = "好活当赏" if b.notes.get("laugh_source", 0.0) else "笑点"
        rows.append((f"笑点区（{laugh_src}）", f"×{b.laugh_zone:.3f}",
                     f"{laugh_src} {_fmt(b.notes.get('laugh_value', 0.0))} → 1 + 值×5/(值+240)"))
    elif b.damage_type in (DamageType.NORMAL, DamageType.DOT):
        rows.append(("增伤区", f"×{b.dmg_zone:.3f}", f"面板 + 技能/属性增伤 {_pct(b.dmg_zone)}"))
        rows.append(("虚弱区", f"×{b.weak_zone:.3f}", f"虚弱 {(1 - b.weak_zone) * 100:.1f}%（1 - 虚弱）"))

    if b.damage_type in (DamageType.BREAK, DamageType.SUPER_BREAK):
        rows.append(("击破特攻区", f"×{b.break_effect_zone:.3f}", f"击破特攻 {_pct(b.break_effect_zone)}"))
        rows.append(("击破增伤区", f"×{b.break_bonus_zone:.3f}", f"击破增伤 {_pct(b.break_bonus_zone)}"))

    rows.append(("易伤区", f"×{b.vuln_zone:.3f}", f"目标易伤 {_pct(b.vuln_zone)}"))
    rows.append(("减伤乘区", f"×{b.reduction:.3f}", "多个减伤乘算（未击破额外 10%，下限 1%）"))
    rows.append(("抗性系数", f"×{b.resistance:.3f}", f"1 - 最终抗性（{(1 - b.resistance) * 100:.1f}%）"))
    rows.append(("防御系数", f"×{b.defense:.3f}", "按攻防等级 / 减防 / 无视防御计算"))
    if b.damage_type in (DamageType.NORMAL, DamageType.DOT, DamageType.ELATION):
        if b.damage_type == DamageType.DOT:
            rows.append(("暴击区", f"×{b.crit:.3f}", "持续伤害默认不暴击"))
        else:
            rows.append(("暴击区", f"×{b.crit:.3f}",
                         "暴击 → 1 + 暴击伤害" if b.crit > 1.0 else "本次未暴击"))
    rows.append(("最终伤害", _fmt(b.final), "各乘区相乘后的单段伤害"))
    return rows


class DamageBreakdownDialog(QDialog):
    """伤害明细展开对话框（双击伤害明细表格的一行打开）。"""

    def __init__(self, log: ActionLog, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("伤害明细 · 各乘区数值")
        self.resize(620, 560)
        self._log = log
        self._records = list(log.damage_records)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # 标题：行动者 / 操作 / 目标
        title = QLabel(
            f"总AV {log.total_av:.1f} · {log.actor_name} · "
            f"{log.action_type} · 总伤害 {log.total_damage:,.0f}"
        )
        title.setStyleSheet(
            f"color: {Colors.GOLD}; font-size: 13px; font-weight: 600;"
        )
        layout.addWidget(title)

        # 多段伤害：下拉切换
        picker_row = QHBoxLayout()
        picker_row.addWidget(QLabel("伤害段："))
        self.segment_combo = QComboBox()
        for i, record in enumerate(self._records):
            type_zh = DAMAGE_TYPE_ZH.get(record.damage_type, record.damage_type.value)
            self.segment_combo.addItem(
                f"第 {i + 1} 段 · {type_zh} · {record.value:,.0f}"
            )
        self.segment_combo.currentIndexChanged.connect(self._refresh_table)
        self.segment_combo.setEnabled(len(self._records) > 1)
        picker_row.addWidget(self.segment_combo, 1)
        layout.addLayout(picker_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f"color: {Colors.BORDER};")
        layout.addWidget(sep)

        # 乘区表格
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["乘区", "数值", "说明"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(26)
        layout.addWidget(self.table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

        self._refresh_table()

    def _refresh_table(self, *_args) -> None:
        """按当前选中的伤害段刷新乘区表格。"""
        index = self.segment_combo.currentIndex()
        if not self._records:
            self.table.setRowCount(0)
            return
        record = self._records[max(0, min(index, len(self._records) - 1))]
        breakdown = record.breakdown
        if breakdown is None:
            self.table.setRowCount(1)
            self.table.setItem(0, 0, QTableWidgetItem("无乘区数据"))
            self.table.setItem(0, 1, QTableWidgetItem("-"))
            self.table.setItem(0, 2, QTableWidgetItem("该记录来自旧存档或手动构造，未保存乘区明细"))
            return
        rows = breakdown_rows(breakdown)
        self.table.setRowCount(len(rows))
        final_row = len(rows) - 1
        for i, (name, value, desc) in enumerate(rows):
            name_item = QTableWidgetItem(name)
            value_item = QTableWidgetItem(value)
            value_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if i == final_row:
                brush = QBrush(QColor(Colors.GOLD))
                for item in (name_item, value_item):
                    item.setForeground(brush)
            self.table.setItem(i, 0, name_item)
            self.table.setItem(i, 1, value_item)
            self.table.setItem(i, 2, QTableWidgetItem(desc))
