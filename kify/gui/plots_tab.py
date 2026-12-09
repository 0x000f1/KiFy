from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSplitter,
    QTextEdit, QVBoxLayout, QWidget,
)

from ..config import KifyConfig, PCB_SUBSTRATES
from ..models import BoardModel
from ..physics import compute_thermal_sweep


class ThermalPlotCanvas(QWidget):
    """Pure-Qt interactive T(I) thermal sweep plot with crosshair & component readout."""

    componentHovered = Signal(object)

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: BoardModel | None = None
        self.currents: list[float] = []
        self.curves: dict[str, list[float]] = {}
        self.visible_curves: set[str] | None = None
        self._hover_pos: QPointF | None = None
        self.setMinimumHeight(420)
        self.setMouseTracking(True)

    def refresh(self, board: BoardModel | None):
        same_board = self.board is not None and board is not None and self.board.file_path == board.file_path
        self.board = board
        if not board:
            self.currents = []
            self.curves = {}
            self.visible_curves = None
            self.update()
            return
        operating_current = self.cfg.sim_iload_a
        self.currents = sorted({
            0.1 + 0.5 * i for i in range(30)
        } | {15.0, operating_current})
        previous_selection = self.visible_curves if same_board else None
        self.curves = compute_thermal_sweep(board, self.cfg, self.currents)
        if previous_selection is None:
            self.visible_curves = set(self.curves)
        else:
            self.visible_curves = previous_selection & self.curves.keys()
        self.update()

    def set_visible_curves(self, names: set[str]):
        self.visible_curves = names & self.curves.keys()
        self.update()

    def operating_value(self, name: str) -> float | None:
        values = self.curves.get(name)
        if values is None or len(values) != len(self.currents) or not values:
            return None
        operating_current = self.cfg.sim_iload_a
        nearest = min(range(len(self.currents)), key=lambda index: abs(self.currents[index] - operating_current))
        return values[nearest]

    def _interpolate_at_current(self, name: str, current_a: float) -> float | None:
        ys = self.curves.get(name)
        xs = self.currents
        if not ys or len(ys) != len(xs):
            return None
        if current_a <= xs[0]:
            return ys[0]
        if current_a >= xs[-1]:
            return ys[-1]
        for i in range(len(xs) - 1):
            x0, x1 = xs[i], xs[i + 1]
            if x0 <= current_a <= x1:
                span = max(1e-9, x1 - x0)
                t = (current_a - x0) / span
                return ys[i] + t * (ys[i + 1] - ys[i])
        return ys[-1]

    def curve_color(self, name: str) -> QColor:
        palette = ["#ff7b72", "#79c0ff", "#56d364", "#e3b341", "#d2a8ff", "#ffffff", "#39c5cf", "#ffa657"]
        names = list(self.curves)
        return QColor(palette[names.index(name) % len(palette)])

    def mouseMoveEvent(self, event):
        self._hover_pos = event.position()
        self.update()

    def leaveEvent(self, event):
        self._hover_pos = None
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0d1117"))

        pad_l, pad_r, pad_t, pad_b = 62, 24, 34, 42
        w = max(50, self.width() - pad_l - pad_r)
        h = max(50, self.height() - pad_t - pad_b)
        plot = QRectF(pad_l, pad_t, w, h)

        p.setPen(QColor("#e6edf3"))
        p.setFont(QFont("Sans", 10, QFont.Bold))
        p.drawText(
            QRectF(pad_l, 6, w, 24),
            Qt.AlignLeft,
            f"Thermal Sweep T(I) @ Vin={self.cfg.sim_vin_v:.1f}V, Tamb={self.cfg.ambient_temp_c:.0f}°C  [{self.cfg.substrate}]",
        )

        if not self.curves:
            p.setPen(QColor("#6e7681"))
            p.drawText(plot, Qt.AlignCenter, "Load a .kicad_pro or .kicad_pcb to plot Temperature vs. Current curves")
            return

        visible_curves = {
            name: values for name, values in self.curves.items()
            if self.visible_curves is None or name in self.visible_curves
        }
        if not visible_curves:
            p.setPen(QColor("#6e7681"))
            p.drawText(plot, Qt.AlignCenter, "Select one or more plot series from the list")
            return

        y_min = max(0.0, self.cfg.ambient_temp_c - 5.0)
        y_max = max(self.cfg.thermal_fail_c + 15.0, max(max(vs) for vs in visible_curves.values()) + 8.0)
        x_min, x_max = min(self.currents), max(self.currents)

        def map_pt(xv: float, yv: float) -> QPointF:
            sx = plot.left() + (xv - x_min) / max(1e-6, x_max - x_min) * plot.width()
            sy = plot.bottom() - (yv - y_min) / max(1e-6, y_max - y_min) * plot.height()
            return QPointF(sx, sy)

        # Grid & Axis Labels
        p.setPen(QPen(QColor("#21262d"), 1))
        for i in range(6):
            yv = y_min + i * (y_max - y_min) / 5.0
            sy = map_pt(x_min, yv).y()
            p.drawLine(QPointF(plot.left(), sy), QPointF(plot.right(), sy))
            p.setPen(QColor("#8b949e"))
            p.setFont(QFont("Monospace", 8))
            p.drawText(QRectF(4, sy - 8, pad_l - 8, 16), Qt.AlignRight | Qt.AlignVCenter, f"{yv:.0f}°C")
            p.setPen(QPen(QColor("#21262d"), 1))

        x_step = max(1, int((x_max - x_min) / 10))
        for xv in range(int(x_min) + 1, int(x_max) + 1, x_step):
            sx = map_pt(float(xv), y_min).x()
            p.drawLine(QPointF(sx, plot.top()), QPointF(sx, plot.bottom()))
            p.setPen(QColor("#8b949e"))
            p.drawText(QRectF(sx - 22, plot.bottom() + 6, 44, 16), Qt.AlignCenter, f"{xv}A")
            p.setPen(QPen(QColor("#21262d"), 1))

        p.setPen(QPen(QColor("#30363d"), 1.5))
        p.drawRect(plot)

        for lim, col, lbl in ((self.cfg.thermal_warn_c, "#d29922", "WARN"), (self.cfg.thermal_fail_c, "#f85149", "FAIL")):
            if y_min <= lim <= y_max:
                sy = map_pt(x_min, lim).y()
                p.setPen(QPen(QColor(col), 1.4, Qt.DashLine))
                p.drawLine(QPointF(plot.left(), sy), QPointF(plot.right(), sy))
                p.drawText(QPointF(plot.right() - 78, sy - 4), f"{lbl} {lim:.0f}°C")

        p.setPen(QColor("#58a6ff"))
        p.setFont(QFont("Monospace", 8, QFont.Bold))
        op_x = map_pt(self.cfg.sim_iload_a, y_min).x()
        p.drawLine(QPointF(op_x, plot.top()), QPointF(op_x, plot.bottom()))
        p.drawText(
            QPointF(min(op_x + 4, plot.right() - 125), plot.top() + 14),
            f"Operating: {self.cfg.sim_iload_a:.2f} A",
        )

        # Determine hovered curve if cursor is inside plot area
        hovered_name: str | None = None
        hover_i: float | None = None
        hover_vals: list[tuple[str, float, QPointF]] = []

        if self._hover_pos is not None and plot.contains(self._hover_pos):
            frac_x = (self._hover_pos.x() - plot.left()) / max(1e-6, plot.width())
            hover_i = x_min + max(0.0, min(1.0, frac_x)) * (x_max - x_min)
            for name in visible_curves:
                t_val = self._interpolate_at_current(name, hover_i)
                if t_val is not None:
                    hover_vals.append((name, t_val, map_pt(hover_i, t_val)))
            if hover_vals:
                hovered_name = min(
                    hover_vals,
                    key=lambda item: abs(item[2].y() - self._hover_pos.y()),
                )[0]
                if self.board and hovered_name in self.board.components:
                    self.componentHovered.emit(self.board.components[hovered_name])

        # Draw curves (highlight the hovered series)
        for name, ys in visible_curves.items():
            col = self.curve_color(name)
            is_hi = name == hovered_name
            width = 3.4 if is_hi else (2.4 if name == "Board Max" else 1.7)
            p.setPen(QPen(col, width))
            pts = [map_pt(x, y) for x, y in zip(self.currents, ys)]
            for a, b in zip(pts[:-1], pts[1:]):
                p.drawLine(a, b)

        # Draw Crosshair & Floating Component Readout Card
        if self._hover_pos is not None and plot.contains(self._hover_pos) and hover_i is not None and hover_vals:
            cx = self._hover_pos.x()
            cy = self._hover_pos.y()

            # Crosshair lines
            ch_pen = QPen(QColor(210, 220, 235, 165), 1.0, Qt.DashLine)
            p.setPen(ch_pen)
            p.drawLine(QPointF(cx, plot.top()), QPointF(cx, plot.bottom()))
            p.drawLine(QPointF(plot.left(), cy), QPointF(plot.right(), cy))

            # Center crosshair target ring
            p.setPen(QPen(QColor("#58a6ff"), 1.3))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 5.0, 5.0)

            # Dots on all visible curves at hovered current I
            snapped_pt: QPointF | None = None
            for name, _t_val, pt in hover_vals:
                col = self.curve_color(name)
                if name == hovered_name:
                    snapped_pt = pt
                    p.setPen(QPen(QColor("#ffffff"), 2.0))
                    p.setBrush(QBrush(col))
                    p.drawEllipse(pt, 5.5, 5.5)
                else:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(col))
                    p.drawEllipse(pt, 3.0, 3.0)

            # Floating tooltip card near crosshair
            sorted_vals = sorted(hover_vals, key=lambda item: (item[0] != hovered_name, -item[1]))
            shown = sorted_vals[:8]
            card_lines: list[tuple[QColor, str, bool]] = [
                (QColor("#58a6ff"), f"Load Current: {hover_i:.2f} A  (Vin={self.cfg.sim_vin_v:.1f} V)", True)
            ]
            for name, t_val, _pt in shown:
                comp = self.board.components.get(name) if self.board else None
                desc = f"{name} ({comp.value[:14]})" if comp else name
                prefix = "▶ " if name == hovered_name else "  "
                card_lines.append((self.curve_color(name), f"{prefix}{desc}: {t_val:.1f} °C", name == hovered_name))

            card_w = 275
            card_h = 16 * len(card_lines) + 12
            anchor_y = snapped_pt.y() if snapped_pt is not None else cy
            tx = cx + 14 if (cx + 14 + card_w <= plot.right()) else max(plot.left() + 4, cx - card_w - 14)
            ty = max(plot.top() + 4, min(plot.bottom() - card_h - 4, anchor_y - card_h * 0.4))

            p.setBrush(QBrush(QColor(13, 17, 23, 240)))
            p.setPen(QPen(QColor("#58a6ff"), 1.3))
            p.drawRoundedRect(QRectF(tx, ty, card_w, card_h), 6, 6)

            for idx, (col, text, bold) in enumerate(card_lines):
                p.setPen(col)
                p.setFont(QFont("Monospace", 8, QFont.Bold if bold else QFont.Normal))
                p.drawText(QPointF(tx + 8, ty + 16 + idx * 16), text)


class SimulationAndProofsTab(QWidget):
    """Explicit operating-point inputs, large interactive thermal plots, and physics proofs."""

    simulationChanged = Signal()
    exportPlotRequested = Signal()

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: BoardModel | None = None
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        ctrl_box = QGroupBox("Live Operating Point & PCB Substrate")
        ctrl_lay = QVBoxLayout(ctrl_box)
        ctrl_lay.setContentsMargins(8, 6, 8, 6)
        ctrl_lay.setSpacing(4)
        self.vin_input = self._number_input(0.1, 100.0, self.cfg.sim_vin_v, 2, " V")
        self.current_input = self._number_input(0.1, 15.0, self.cfg.sim_iload_a, 2, " A")
        self.ambient_input = self._number_input(-20.0, 85.0, self.cfg.ambient_temp_c, 1, " °C")
        self.runtime_input = self._number_input(
            1.0 / 60.0, 10.0, self.cfg.sim_duration_min / 60.0, 2, " h"
        )
        self.sub_cb = QComboBox()
        self.sub_cb.addItems(list(PCB_SUBSTRATES.keys()))
        self.sub_cb.setCurrentText(self.cfg.substrate)
        self.sub_cb.setMinimumWidth(190)
        self.vin_input.setFixedWidth(110)
        self.current_input.setFixedWidth(110)
        self.ambient_input.setFixedWidth(110)
        self.runtime_input.setFixedWidth(110)
        inputs = QHBoxLayout()
        for label, widget in (
            ("Vin", self.vin_input),
            ("Load", self.current_input),
            ("Tamb", self.ambient_input),
            ("Runtime", self.runtime_input),
            ("Substrate", self.sub_cb),
        ):
            inputs.addWidget(QLabel(label))
            inputs.addWidget(widget)
        inputs.addStretch()
        ctrl_lay.addLayout(inputs)

        btn_png = QPushButton("Export Plot PNG")
        btn_png.clicked.connect(self.exportPlotRequested.emit)
        self.run_button = QPushButton("Run Simulation (OK)")
        self.run_button.setObjectName("primary")
        self.run_button.clicked.connect(self._apply_operating_point)
        actions = QHBoxLayout()
        self.room_snapshot_button = QPushButton("Room snapshot · 25 °C")
        self.room_snapshot_button.clicked.connect(lambda: self._run_ambient_preset(25.0))
        self.outdoor_snapshot_button = QPushButton("Outdoor average · 10 °C")
        self.outdoor_snapshot_button.clicked.connect(lambda: self._run_ambient_preset(10.0))
        actions.addWidget(self.room_snapshot_button)
        actions.addWidget(self.outdoor_snapshot_button)
        actions.addStretch()
        actions.addWidget(btn_png)
        actions.addWidget(self.run_button)
        actions.insertWidget(0, QLabel("Quick snapshots:"))
        ctrl_lay.addLayout(actions)
        root.addWidget(ctrl_box)

        # Vertical splitter: large dominant thermal plot on top, compact proofs & formulas below
        main_split = QSplitter(Qt.Vertical)

        self.canvas = ThermalPlotCanvas(self.cfg)
        plot_panel = QWidget()
        plot_layout = QHBoxLayout(plot_panel)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        plot_layout.setSpacing(6)
        plot_layout.addWidget(self.canvas, 5)

        series_box = QGroupBox("Series · @ Operating Point")
        series_box.setMaximumWidth(310)
        series_layout = QVBoxLayout(series_box)
        series_layout.setContentsMargins(6, 6, 6, 6)
        series_actions = QHBoxLayout()
        show_all_button = QPushButton("Show all")
        hide_all_button = QPushButton("Hide all")
        show_all_button.clicked.connect(lambda: self._set_all_curves_visible(True))
        hide_all_button.clicked.connect(lambda: self._set_all_curves_visible(False))
        series_actions.addWidget(show_all_button)
        series_actions.addWidget(hide_all_button)
        series_layout.addLayout(series_actions)
        self.curve_list = QListWidget()
        self.curve_list.itemChanged.connect(self._update_visible_curves)
        series_layout.addWidget(self.curve_list)
        plot_layout.addWidget(series_box, 2)
        main_split.addWidget(plot_panel)

        bottom_panel = QWidget()
        bottom_layout = QHBoxLayout(bottom_panel)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(6)

        proofs_box = QGroupBox("Engineering & Physics Proofs (Live Substituted Values)")
        proofs_lay = QVBoxLayout(proofs_box)
        proofs_lay.setContentsMargins(6, 6, 6, 6)
        self.proofs_view = QTextEdit()
        self.proofs_view.setReadOnly(True)
        self.proofs_view.setStyleSheet("font-family: Monospace; font-size: 11px;")
        proofs_lay.addWidget(self.proofs_view)
        bottom_layout.addWidget(proofs_box, 3)

        fbox = QGroupBox("Formula Overrides (AST Safe Math)")
        fl = QFormLayout(fbox)
        fl.setContentsMargins(6, 6, 6, 6)
        self.ed_z0 = QLineEdit(self.cfg.formula_z0_microstrip)
        self.ed_amp = QLineEdit(self.cfg.formula_ipc_ampacity)
        self.ed_fb = QLineEdit(self.cfg.formula_fb_vout)
        btn_apply_f = QPushButton("Apply Formulas & Re-Simulate")
        btn_apply_f.clicked.connect(self._apply_formulas)
        self.formula_button = btn_apply_f
        fl.addRow("Microstrip Z₀:", self.ed_z0)
        fl.addRow("IPC Ampacity:", self.ed_amp)
        fl.addRow("Buck Vout:", self.ed_fb)
        fl.addRow(btn_apply_f)
        bottom_layout.addWidget(fbox, 2)

        main_split.addWidget(bottom_panel)
        main_split.setSizes([640, 195])
        root.addWidget(main_split, 1)

    @staticmethod
    def _number_input(
        minimum: float, maximum: float, value: float, decimals: int, suffix: str
    ) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(minimum, maximum)
        spin.setDecimals(decimals)
        spin.setSingleStep(0.1 if decimals > 1 else 1.0)
        spin.setKeyboardTracking(False)
        spin.setSuffix(suffix)
        spin.setValue(value)
        return spin

    def _run_ambient_preset(self, ambient_temp_c: float):
        self.ambient_input.setValue(ambient_temp_c)
        self._apply_operating_point()

    def _apply_operating_point(self):
        self.cfg.sim_vin_v = self.vin_input.value()
        self.cfg.sim_iload_a = self.current_input.value()
        self.cfg.ambient_temp_c = self.ambient_input.value()
        self.cfg.sim_duration_min = self.runtime_input.value() * 60.0
        self.cfg.substrate = self.sub_cb.currentText()
        self.simulationChanged.emit()

    def set_running(self, running: bool):
        for widget in (
            self.vin_input,
            self.current_input,
            self.ambient_input,
            self.runtime_input,
            self.sub_cb,
            self.room_snapshot_button,
            self.outdoor_snapshot_button,
            self.run_button,
            self.formula_button,
        ):
            widget.setEnabled(not running)

    def _apply_formulas(self):
        self.cfg.formula_z0_microstrip = self.ed_z0.text().strip()
        self.cfg.formula_ipc_ampacity = self.ed_amp.text().strip()
        self.cfg.formula_fb_vout = self.ed_fb.text().strip()
        self.simulationChanged.emit()

    def refresh(self, board: BoardModel | None):
        self.board = board
        self.vin_input.setValue(self.cfg.sim_vin_v)
        self.current_input.setValue(self.cfg.sim_iload_a)
        self.ambient_input.setValue(self.cfg.ambient_temp_c)
        self.runtime_input.setValue(self.cfg.sim_duration_min / 60.0)
        self.sub_cb.setCurrentText(self.cfg.substrate)
        self.canvas.refresh(board)
        self._refresh_curve_list()
        if not board:
            self.proofs_view.clear()
            return
        lines = []
        for title, formula, subst in board.proofs:
            lines.append(f"=== {title} ===\n  Formula: {formula}\n  Result : {subst}\n")
        self.proofs_view.setPlainText("\n".join(lines))

    def _refresh_curve_list(self):
        selected = self.canvas.visible_curves
        self.curve_list.blockSignals(True)
        self.curve_list.clear()
        for name in self.canvas.curves:
            temperature = self.canvas.operating_value(name)
            if name == "Board Max":
                label = f"Board maximum — {temperature:.2f} °C" if temperature is not None else name
            else:
                comp = self.board.components.get(name) if self.board else None
                if comp:
                    label = f"{comp.ref} — {comp.value} ({comp.category}) — {temperature:.2f} °C"
                else:
                    label = f"{name} — {temperature:.2f} °C" if temperature is not None else name
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setForeground(self.canvas.curve_color(name))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if selected is None or name in selected
                else Qt.CheckState.Unchecked
            )
            self.curve_list.addItem(item)
        self.curve_list.blockSignals(False)

    def _update_visible_curves(self, _item: QListWidgetItem | None = None):
        names = {
            self.curve_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.curve_list.count())
            if self.curve_list.item(index).checkState() == Qt.CheckState.Checked
        }
        self.canvas.set_visible_curves(names)

    def _set_all_curves_visible(self, visible: bool):
        state = Qt.CheckState.Checked if visible else Qt.CheckState.Unchecked
        self.curve_list.blockSignals(True)
        for index in range(self.curve_list.count()):
            self.curve_list.item(index).setCheckState(state)
        self.curve_list.blockSignals(False)
        self._update_visible_curves()