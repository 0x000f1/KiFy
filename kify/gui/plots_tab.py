from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSlider, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from ..config import KifyConfig, PCB_SUBSTRATES
from ..models import BoardModel
from ..physics import compute_thermal_sweep


class ThermalPlotCanvas(QWidget):
    """Pure-Qt real-time T(I) thermal sweep plot widget (exportable to PNG)."""

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: BoardModel | None = None
        self.currents = [0.5 + 0.5 * i for i in range(20)]  # 0.5 A .. 10.0 A
        self.curves: dict[str, list[float]] = {}
        self.setMinimumHeight(320)

    def refresh(self, board: BoardModel | None):
        self.board = board
        self.curves = compute_thermal_sweep(board, self.cfg, self.currents) if board else {}
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0d1117"))

        pad_l, pad_r, pad_t, pad_b = 58, 24, 34, 44
        w = max(50, self.width() - pad_l - pad_r)
        h = max(50, self.height() - pad_t - pad_b)
        plot = QRectF(pad_l, pad_t, w, h)

        p.setPen(QColor("#e6edf3"))
        p.setFont(QFont("Sans", 10, QFont.Bold))
        p.drawText(QRectF(pad_l, 6, w, 24), Qt.AlignLeft,
                   f"Thermal Sweep T(I) @ Vin={self.cfg.sim_vin_v:.1f}V, Tamb={self.cfg.ambient_temp_c:.0f}°C  [{self.cfg.substrate}]")

        if not self.curves:
            p.setPen(QColor("#6e7681"))
            p.drawText(plot, Qt.AlignCenter, "Load a .kicad_pcb to plot Temperature vs. Current curves")
            return

        y_min = max(0.0, self.cfg.ambient_temp_c - 5.0)
        y_max = max(self.cfg.thermal_fail_c + 15.0, max(max(vs) for vs in self.curves.values()) + 8.0)
        x_min, x_max = self.currents[0], self.currents[-1]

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

        for xv in range(1, 11):
            sx = map_pt(float(xv), y_min).x()
            p.drawLine(QPointF(sx, plot.top()), QPointF(sx, plot.bottom()))
            p.setPen(QColor("#8b949e"))
            p.drawText(QRectF(sx - 16, plot.bottom() + 6, 32, 16), Qt.AlignCenter, f"{xv}A")
            p.setPen(QPen(QColor("#21262d"), 1))

        p.setPen(QPen(QColor("#30363d"), 1.5))
        p.drawRect(plot)

        for lim, col, lbl in ((self.cfg.thermal_warn_c, "#d29922", "WARN"), (self.cfg.thermal_fail_c, "#f85149", "FAIL")):
            if y_min <= lim <= y_max:
                sy = map_pt(x_min, lim).y()
                p.setPen(QPen(QColor(col), 1.4, Qt.DashLine))
                p.drawLine(QPointF(plot.left(), sy), QPointF(plot.right(), sy))
                p.drawText(QPointF(plot.right() - 78, sy - 4), f"{lbl} {lim:.0f}°C")

        sx_op = map_pt(self.cfg.sim_iload_a, y_min).x()
        p.setPen(QPen(QColor("#58a6ff"), 1.5, Qt.DotLine))
        p.drawLine(QPointF(sx_op, plot.top()), QPointF(sx_op, plot.bottom()))

        palette = ["#ff7b72", "#79c0ff", "#56d364", "#e3b341", "#d2a8ff", "#ffffff"]
        lx, ly = plot.left() + 12, plot.top() + 14
        for idx, (name, ys) in enumerate(self.curves.items()):
            col = QColor(palette[idx % len(palette)])
            p.setPen(QPen(col, 2.6 if name == "Board Max" else 1.8))
            pts = [map_pt(x, y) for x, y in zip(self.currents, ys)]
            for a, b in zip(pts[:-1], pts[1:]):
                p.drawLine(a, b)
            p.fillRect(QRectF(lx, ly - 6, 12, 4), col)
            p.setFont(QFont("Monospace", 8, QFont.Bold if name == "Board Max" else QFont.Normal))
            p.drawText(QPointF(lx + 18, ly), name)
            ly += 15


class SimulationAndProofsTab(QWidget):
    """Live V/I/Tamb Sliders + Substrate Selector + Thermal Plot + Editable Physics Formulas."""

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

        self.lbl_vin = QLabel(f"Vin: {self.cfg.sim_vin_v:.1f} V")
        self.sl_vin = QSlider(Qt.Horizontal)
        self.sl_vin.setRange(10, 1000)
        self.sl_vin.setValue(int(self.cfg.sim_vin_v * 10))
        self.sl_vin.valueChanged.connect(self._on_sliders)

        self.lbl_i = QLabel(f"Iload: {self.cfg.sim_iload_a:.1f} A")
        self.sl_i = QSlider(Qt.Horizontal)
        self.sl_i.setRange(1, 150)
        self.sl_i.setValue(int(self.cfg.sim_iload_a * 10))
        self.sl_i.valueChanged.connect(self._on_sliders)

        self.lbl_duration = QLabel()
        hours, minutes = divmod(int(self.cfg.sim_duration_min), 60)
        self.lbl_duration.setText(f"Runtime: {hours} h {minutes:02} min" if hours else f"Runtime: {minutes} min")
        self.sl_duration = QSlider(Qt.Horizontal)
        self.sl_duration.setRange(1, 600)
        self.sl_duration.setValue(max(1, min(600, int(self.cfg.sim_duration_min))))
        self.sl_duration.valueChanged.connect(self._on_sliders)

        self.lbl_t = QLabel(f"Tamb: {self.cfg.ambient_temp_c:.0f} °C")
        self.sl_t = QSlider(Qt.Horizontal)
        self.sl_t.setRange(10, 65)
        self.sl_t.setValue(int(self.cfg.ambient_temp_c))
        self.sl_t.valueChanged.connect(self._on_sliders)

        self.sub_cb = QComboBox()
        self.sub_cb.addItems(list(PCB_SUBSTRATES.keys()))
        self.sub_cb.setCurrentText(self.cfg.substrate)
        self.sub_cb.currentTextChanged.connect(self._on_substrate)

        btn_png = QPushButton("Export Plot PNG")
        btn_png.clicked.connect(self.exportPlotRequested.emit)

        operating_row = QHBoxLayout()
        for label, slider in (
            (self.lbl_vin, self.sl_vin),
            (self.lbl_i, self.sl_i),
            (self.lbl_t, self.sl_t),
        ):
            operating_row.addWidget(label)
            operating_row.addWidget(slider, 1)
        runtime_row = QHBoxLayout()
        runtime_row.addWidget(self.lbl_duration)
        runtime_row.addWidget(self.sl_duration, 1)
        runtime_row.addWidget(QLabel("Substrate:"))
        runtime_row.addWidget(self.sub_cb)
        runtime_row.addWidget(btn_png)
        ctrl_lay.addLayout(operating_row)
        ctrl_lay.addLayout(runtime_row)
        root.addWidget(ctrl_box)

        split = QSplitter(Qt.Horizontal)
        self.canvas = ThermalPlotCanvas(self.cfg)
        split.addWidget(self.canvas)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.addWidget(QLabel("<b>Engineering & Physics Proofs (Live Substituted Values):</b>"))
        self.proofs_view = QTextEdit()
        self.proofs_view.setReadOnly(True)
        self.proofs_view.setStyleSheet("font-family: Monospace; font-size: 11px;")
        rv.addWidget(self.proofs_view, 2)

        fbox = QGroupBox("Formula Overrides (Deterministic Python Math)")
        fl = QFormLayout(fbox)
        self.ed_z0 = QLineEdit(self.cfg.formula_z0_microstrip)
        self.ed_amp = QLineEdit(self.cfg.formula_ipc_ampacity)
        self.ed_fb = QLineEdit(self.cfg.formula_fb_vout)
        btn_apply_f = QPushButton("Apply Formulas & Re-Simulate")
        btn_apply_f.clicked.connect(self._apply_formulas)
        fl.addRow("Microstrip Z₀:", self.ed_z0)
        fl.addRow("IPC Ampacity:", self.ed_amp)
        fl.addRow("Buck Vout:", self.ed_fb)
        fl.addRow(btn_apply_f)
        rv.addWidget(fbox, 1)

        split.addWidget(right)
        split.setSizes([640, 480])
        root.addWidget(split, 1)

    def _on_sliders(self):
        self.cfg.sim_vin_v = self.sl_vin.value() / 10.0
        self.cfg.sim_iload_a = self.sl_i.value() / 10.0
        self.cfg.ambient_temp_c = float(self.sl_t.value())
        self.cfg.sim_duration_min = float(self.sl_duration.value())
        self._update_control_labels()
        self.simulationChanged.emit()

    def _update_control_labels(self):
        self.lbl_vin.setText(f"Vin: {self.cfg.sim_vin_v:.1f} V")
        self.lbl_i.setText(f"Iload: {self.cfg.sim_iload_a:.1f} A")
        self.lbl_t.setText(f"Tamb: {self.cfg.ambient_temp_c:.0f} °C")
        hours, minutes = divmod(int(self.cfg.sim_duration_min), 60)
        duration = f"{hours} h {minutes:02} min" if hours else f"{minutes} min"
        self.lbl_duration.setText(f"Runtime: {duration}")

    def _on_substrate(self, text: str):
        self.cfg.substrate = text
        self.simulationChanged.emit()

    def _apply_formulas(self):
        self.cfg.formula_z0_microstrip = self.ed_z0.text().strip()
        self.cfg.formula_ipc_ampacity = self.ed_amp.text().strip()
        self.cfg.formula_fb_vout = self.ed_fb.text().strip()
        self.simulationChanged.emit()

    def refresh(self, board: BoardModel | None):
        self.board = board
        self.sl_vin.blockSignals(True)
        self.sl_i.blockSignals(True)
        self.sl_t.blockSignals(True)
        self.sl_duration.blockSignals(True)
        self.sub_cb.blockSignals(True)
        self.sl_vin.setValue(int(round(self.cfg.sim_vin_v * 10)))
        self.sl_i.setValue(int(round(self.cfg.sim_iload_a * 10)))
        self.sl_t.setValue(int(round(self.cfg.ambient_temp_c)))
        self.sl_duration.setValue(int(round(self.cfg.sim_duration_min)))
        self.sub_cb.setCurrentText(self.cfg.substrate)
        self.sl_vin.blockSignals(False)
        self.sl_i.blockSignals(False)
        self.sl_t.blockSignals(False)
        self.sl_duration.blockSignals(False)
        self.sub_cb.blockSignals(False)
        self._update_control_labels()
        self.canvas.refresh(board)
        if not board:
            self.proofs_view.clear()
            return
        lines = []
        for title, formula, subst in board.proofs:
            lines.append(f"=== {title} ===\n  Formula: {formula}\n  Result : {subst}\n")
        self.proofs_view.setPlainText("\n".join(lines))