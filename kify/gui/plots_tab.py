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
    """Pure-Qt interactive T(I) thermal sweep plot widget with crosshair cursor readout."""

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: BoardModel | None = None
        self.currents: list[float] = []
        self.curves: dict[str, list[float]] = {}
        self.visible_curves: set[str] | None = None
        self._hover_pos: QPointF | None = None
        self._last_plot_rect = QRectF()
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

    def curve_color(self, name: str) -> QColor:
        palette = ["#ff7b72", "#79c0ff", "#56d364", "#e3b341", "#d2a8ff", "#ffffff"]
        names = list(self.curves)
        return QColor(palette[names.index(name) % len(palette)])

    def mouseMoveEvent(self, event):
        self._hover_pos = event.position()
        if self.curves:
            self.update()

    def leaveEvent(self, event):
        self._hover_pos = None
        self.update()

    @staticmethod
    def _interpolate_y(xs: list[float], ys: list[float], x_target: float) -> float:
        if not xs or not ys:
            return 0.0
        if x_target <= xs[0]:
            return ys[0]
        if x_target >= xs[-1]:
            return ys[-1]
        for i in range(len(xs) - 1):
            if xs[i] <= x_target <= xs[i + 1]:
                span = max(1e-9, xs[i + 1] - xs[i])
                f = (x_target - xs[i]) / span
                return ys[i] + f * (ys[i + 1] - ys[i])
        return ys[-1]

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0d1117"))

        pad_l, pad_r, pad_t, pad_b = 58, 24, 34, 44
        w = max(50, self.width() - pad_l - pad_r)
        h = max(50, self.height() - pad_t - pad_b)
        plot = QRectF(pad_l, pad_t, w, h)
        self._last_plot_rect = plot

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
            QPointF(min(op_x + 4, plot.right() - 112), plot.top() + 12),
            f"Operating: {self.cfg.sim_iload_a:.2f} A",
        )

        for name, ys in visible_curves.items():
            col = self.curve_color(name)
            p.setPen(QPen(col, 2.6 if name == "Board Max" else 1.8))
            pts = [map_pt(x, y) for x, y in zip(self.currents, ys)]
            for a, b in zip(pts[:-1], pts[1:]):
                p.drawLine(a, b)

        # Interactive Crosshair Cursor + Live Component Temperature Readout
        if self._hover_pos is not None and plot.contains(self._hover_pos):
            hx = self._hover_pos.x()
            hy = self._hover_pos.y()
            hover_i = x_min + (hx - plot.left()) / max(1e-6, plot.width()) * (x_max - x_min)
            hover_i = max(x_min, min(x_max, hover_i))

            cross_pen = QPen(QColor(148, 163, 184, 175), 1.0, Qt.DashLine)
            p.setPen(cross_pen)
            p.drawLine(QPointF(hx, plot.top()), QPointF(hx, plot.bottom()))
            p.drawLine(QPointF(plot.left(), hy), QPointF(plot.right(), hy))

            readings: list[tuple[float, str, QColor]] = []
            for name, ys in visible_curves.items():
                t_val = self._interpolate_y(self.currents, ys, hover_i)
                col = self.curve_color(name)
                pt = map_pt(hover_i, t_val)
                p.setPen(QPen(QColor("#0d1117"), 1.2))
                p.setBrush(QBrush(col))
                p.drawEllipse(pt, 4.0, 4.0)
                readings.append((t_val, name, col))

            readings.sort(key=lambda item: item[0], reverse=True)
            top_items = readings[:8]
            box_w = 245
            box_h = 26 + 16 * len(top_items)
            bx = hx + 14 if (hx + 14 + box_w) <= plot.right() else max(plot.left() + 4, hx - box_w - 14)
            by = min(plot.bottom() - box_h - 4, max(plot.top() + 4, hy - box_h / 2.0))

            p.setBrush(QBrush(QColor(13, 17, 23, 240)))
            p.setPen(QPen(QColor("#58a6ff"), 1.2))
            p.drawRoundedRect(QRectF(bx, by, box_w, box_h), 5, 5)
            p.setPen(QColor("#79c0ff"))
            p.setFont(QFont("Monospace", 8, QFont.Bold))
            p.drawText(QPointF(bx + 8, by + 16), f"Load Current: {hover_i:.2f} A  (Vin={self.cfg.sim_vin_v:.1f} V)")
            p.setFont(QFont("Monospace", 8))
            for idx, (t_val, name, col) in enumerate(top_items):
                comp = self.board.components.get(name) if self.board else None
                disp = f"{name} ({comp.value[:14]})" if comp else name
                p.setPen(col)
                p.drawText(QPointF(bx + 8, by + 33 + idx * 16), f"• {disp}: {t_val:.1f} °C")


class SimulationAndProofsTab(QWidget):
    """Explicit operating-point inputs, large interactive thermal plot, and editable physics formulas."""

    simulationChanged = Signal()
    exportPlotRequested = Signal()

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: BoardModel | None = None
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)

        ctrl_box = QGroupBox("Live Operating Point & PCB Substrate")
        ctrl_lay = QVBoxLayout(ctrl_box)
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
        self.vin_input.setFixedWidth(115)
        self.current_input.setFixedWidth(115)
        self.ambient_input.setFixedWidth(115)
        self.runtime_input.setFixedWidth(115)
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

        split = QSplitter(Qt.Horizontal)
        self.canvas = ThermalPlotCanvas(self.cfg)
        plot_panel = QWidget()
        plot_layout = QHBoxLayout(plot_panel)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        plot_layout.addWidget(self.canvas, 5)
        series_box = QGroupBox("Series @ Operating Point")
        series_layout = QVBoxLayout(series_box)
        series_actions = QHBoxLayout()
        show_all_button = QPushButton("Show all")
        hide_all_button = QPushButton("Hide all")
        show_all_button.clicked.connect(lambda: self._set_all_curves_visible(True))
        hide_all_button.clicked.connect(lambda: self._set_all_curves_visible(False))
        series_actions.addWidget(show_all_button)
        series_actions.addWidget(hide_all_button)
        series_layout.addLayout(series_actions)
        self.curve_list = QListWidget()
        self.curve_list.setMinimumWidth(210)
        self.curve_list.itemChanged.connect(self._update_visible_curves)
        series_layout.addWidget(self.curve_list)
        plot_layout.addWidget(series_box, 2)
        split.addWidget(plot_panel)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.addWidget(QLabel("<b>Engineering & Physics Proofs (Live Substituted Values):</b>"))
        self.proofs_view = QTextEdit()
        self.proofs_view.setReadOnly(True)
        self.proofs_view.setStyleSheet("font-family: Monospace; font-size: 11px;")
        rv.addWidget(self.proofs_view, 2)

        fbox = QGroupBox("Formula Overrides (AST Safe Math)")
        fl = QFormLayout(fbox)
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
        rv.addWidget(fbox, 1)

        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([960, 380])
        root.addWidget(split, 1)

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