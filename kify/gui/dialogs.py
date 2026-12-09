from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QLabel,
    QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget,
)

from ..config import KifyConfig
from ..models import BoardModel, Component

PIN_ROLES = [
    "signal", "vin", "vcc", "vbus", "power_in", "power_out", "gnd",
    "fb", "sw", "boot", "en", "sda", "scl", "uart_tx", "uart_rx",
    "usb_dp", "usb_dm", "gate", "drain", "source", "cathode", "anode",
]

CATEGORIES = [
    "resistor", "shunt_resistor", "capacitor", "inductor", "mosfet",
    "diode", "schottky_diode", "zener_diode", "tvs_diode", "led",
    "fuse", "connector", "buck_regulator", "gate_driver", "mcu",
    "sensor_ic", "watchdog", "optocoupler", "esd_array", "ic", "other",
]


class ComponentInspectorDialog(QDialog):
    """Edit component overrides (category, ratings, thermal power, Vref, AbsMax) & Pin Roles."""

    def __init__(self, comp: Component, parent=None):
        super().__init__(parent)
        self.comp = comp
        self.setWindowTitle(f"Component & Pin Inspector — {comp.ref} ({comp.value})")
        self.resize(640, 500)

        root = QVBoxLayout(self)

        # Component parameters
        form = QFormLayout()
        self.cat_cb = QComboBox()
        self.cat_cb.setEditable(True)
        self.cat_cb.addItems(CATEGORIES)
        self.cat_cb.setCurrentText(comp.category)
        form.addRow("Category:", self.cat_cb)

        self.v_rate_spin = QDoubleSpinBox()
        self.v_rate_spin.setRange(0.0, 1000.0)
        self.v_rate_spin.setSpecialValueText("Auto / None")
        self.v_rate_spin.setValue(comp.voltage_rating_v or 0.0)
        form.addRow("Voltage Rating (V):", self.v_rate_spin)

        self.pwr_spin = QDoubleSpinBox()
        self.pwr_spin.setRange(0.0, 50.0)
        self.pwr_spin.setDecimals(3)
        self.pwr_spin.setSingleStep(0.05)
        self.pwr_spin.setValue(comp.power_dissipation_w)
        form.addRow("Thermal Power Dissipation (W):", self.pwr_spin)

        self.rth_spin = QDoubleSpinBox()
        self.rth_spin.setRange(0.0, 1000.0)
        self.rth_spin.setDecimals(1)
        self.rth_spin.setSpecialValueText("Unknown / None")
        self.rth_spin.setValue(comp.thermal_resistance_c_per_w or 0.0)
        form.addRow("Effective Thermal Resistance (°C/W):", self.rth_spin)

        self.tj_max_spin = QDoubleSpinBox()
        self.tj_max_spin.setRange(0.0, 250.0)
        self.tj_max_spin.setSpecialValueText("Unknown / None")
        self.tj_max_spin.setValue(comp.max_junction_temp_c or 0.0)
        form.addRow("Maximum Junction Temperature (°C):", self.tj_max_spin)

        self.thermal_uncertainty_spin = QDoubleSpinBox()
        self.thermal_uncertainty_spin.setRange(0.0, 100.0)
        self.thermal_uncertainty_spin.setSuffix(" %")
        self.thermal_uncertainty_spin.setValue(comp.thermal_uncertainty_pct)
        form.addRow("Thermal Estimate Uncertainty:", self.thermal_uncertainty_spin)

        self.vref_spin = QDoubleSpinBox()
        self.vref_spin.setRange(0.0, 20.0)
        self.vref_spin.setDecimals(3)
        self.vref_spin.setSpecialValueText("From Datasheet / None")
        self.vref_spin.setValue(comp.v_ref_override or 0.0)
        form.addRow("Feedback Vref Override (V):", self.vref_spin)

        self.vabs_spin = QDoubleSpinBox()
        self.vabs_spin.setRange(0.0, 500.0)
        self.vabs_spin.setSpecialValueText("From Datasheet / None")
        self.vabs_spin.setValue(comp.v_abs_max_override or 0.0)
        form.addRow("Abs Max Voltage Override (V):", self.vabs_spin)

        root.addLayout(form)

        # Pin Assignment Table
        root.addWidget(QLabel("<b>Pin Role Assignment (auto-parsed from KiCad, override freely):</b>"))
        self.table = QTableWidget(len(comp.pins), 5)
        self.table.setHorizontalHeaderLabels(["Pin #", "KiCad Function", "Pin Type", "Net", "Role"])
        self.combos: list[QComboBox] = []

        for row, pin in enumerate(comp.pins):
            for col, text in enumerate([pin.number, pin.name, pin.pintype, pin.net]):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, col, item)
            cb = QComboBox()
            cb.setEditable(True)
            cb.addItems(PIN_ROLES)
            cb.setCurrentText(pin.role)
            self.table.setCellWidget(row, 4, cb)
            self.combos.append(cb)

        self.table.resizeColumnsToContents()
        root.addWidget(self.table)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def apply(self):
        self.comp.category = self.cat_cb.currentText().strip() or "other"
        self.comp.voltage_rating_v = self.v_rate_spin.value() if self.v_rate_spin.value() > 0 else None
        self.comp.power_dissipation_w = self.pwr_spin.value()
        self.comp.thermal_resistance_c_per_w = self.rth_spin.value() if self.rth_spin.value() > 0 else None
        self.comp.max_junction_temp_c = self.tj_max_spin.value() if self.tj_max_spin.value() > 0 else None
        self.comp.thermal_uncertainty_pct = self.thermal_uncertainty_spin.value()
        self.comp.v_ref_override = self.vref_spin.value() if self.vref_spin.value() > 0 else None
        self.comp.v_abs_max_override = self.vabs_spin.value() if self.vabs_spin.value() > 0 else None
        for pin, cb in zip(self.comp.pins, self.combos):
            pin.role = cb.currentText().strip() or "signal"


class LegendSettingsDialog(QDialog):
    """Configure simulation-adaptive or manual min/max scales for all 2D & 3D legends."""

    def __init__(self, cfg: KifyConfig, board: BoardModel | None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board = board
        self.setWindowTitle("Legend & Color Scale Settings")
        self.resize(500, 460)

        root = QVBoxLayout(self)
        form = QFormLayout()

        # 1. Thermal Legend
        self.thm_mode = QComboBox()
        self.thm_mode.addItems(["auto", "limits", "manual"])
        self.thm_mode.setCurrentText(cfg.legend_thermal_mode)
        form.addRow("Thermal Scale Mode (auto = sim min..peak):", self.thm_mode)

        self.thm_min = QDoubleSpinBox()
        self.thm_min.setRange(-50.0, 250.0)
        self.thm_min.setSuffix(" °C")
        self.thm_min.setValue(cfg.legend_thermal_min_c)
        form.addRow("Thermal Manual Min:", self.thm_min)

        self.thm_max = QDoubleSpinBox()
        self.thm_max.setRange(-40.0, 300.0)
        self.thm_max.setSuffix(" °C")
        self.thm_max.setValue(cfg.legend_thermal_max_c)
        form.addRow("Thermal Manual Max:", self.thm_max)

        # 2. Current Density Legend
        self.cur_mode = QComboBox()
        self.cur_mode.addItems(["auto", "manual"])
        self.cur_mode.setCurrentText(cfg.legend_current_mode)
        form.addRow("Current Density Scale Mode:", self.cur_mode)

        self.cur_min = QDoubleSpinBox()
        self.cur_min.setRange(0.0, 500.0)
        self.cur_min.setSuffix(" A/mm²")
        self.cur_min.setValue(cfg.legend_current_min_a_mm2)
        form.addRow("Current Density Manual Min:", self.cur_min)

        self.cur_max = QDoubleSpinBox()
        self.cur_max.setRange(0.5, 500.0)
        self.cur_max.setSuffix(" A/mm²")
        self.cur_max.setValue(cfg.legend_current_max_a_mm2)
        form.addRow("Current Density Manual Max:", self.cur_max)

        # 3. Impedance Legend
        self.imp_mode = QComboBox()
        self.imp_mode.addItems(["target", "auto", "manual"])
        self.imp_mode.setCurrentText(cfg.legend_impedance_mode)
        form.addRow("Impedance Z₀ Scale Mode:", self.imp_mode)

        self.imp_tol = QDoubleSpinBox()
        self.imp_tol.setRange(1.0, 80.0)
        self.imp_tol.setSuffix(" %")
        self.imp_tol.setValue(cfg.legend_impedance_tol_pct)
        form.addRow("Impedance Target Tolerance:", self.imp_tol)

        self.imp_min = QDoubleSpinBox()
        self.imp_min.setRange(1.0, 300.0)
        self.imp_min.setSuffix(" Ω")
        self.imp_min.setValue(cfg.legend_impedance_min_ohm)
        form.addRow("Impedance Manual Min:", self.imp_min)

        self.imp_max = QDoubleSpinBox()
        self.imp_max.setRange(5.0, 400.0)
        self.imp_max.setSuffix(" Ω")
        self.imp_max.setValue(cfg.legend_impedance_max_ohm)
        form.addRow("Impedance Manual Max:", self.imp_max)

        # 4. Current Flow Animation Threshold
        self.flow_min = QDoubleSpinBox()
        self.flow_min.setRange(0.01, 50.0)
        self.flow_min.setDecimals(2)
        self.flow_min.setSuffix(" A")
        self.flow_min.setValue(cfg.legend_flow_min_a)
        form.addRow("Animated Flow Min Current:", self.flow_min)

        root.addLayout(form)

        if board and board.thermal:
            info = QLabel(
                f"Active simulation thermal range: {board.thermal.min_temp_c:.1f} °C .. "
                f"{board.thermal.max_temp_c:.1f} °C (in 'auto' mode, peak temperature maps to full hot yellow/white)."
            )
            info.setWordWrap(True)
            root.addWidget(info)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def apply(self):
        self.cfg.legend_thermal_mode = self.thm_mode.currentText()
        self.cfg.legend_thermal_min_c = self.thm_min.value()
        self.cfg.legend_thermal_max_c = self.thm_max.value()
        self.cfg.legend_current_mode = self.cur_mode.currentText()
        self.cfg.legend_current_min_a_mm2 = self.cur_min.value()
        self.cfg.legend_current_max_a_mm2 = self.cur_max.value()
        self.cfg.legend_impedance_mode = self.imp_mode.currentText()
        self.cfg.legend_impedance_tol_pct = self.imp_tol.value()
        self.cfg.legend_impedance_min_ohm = self.imp_min.value()
        self.cfg.legend_impedance_max_ohm = self.imp_max.value()
        self.cfg.legend_flow_min_a = self.flow_min.value()


class SettingsDialog(QDialog):
    """Comprehensive KiCad-style customization dialog (Theme, Rules, Physics, Legends, Rails)."""

    def __init__(self, cfg: KifyConfig, board: BoardModel | None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board = board
        self.setWindowTitle("KiFy Settings & Simulation Parameters")
        self.resize(640, 540)

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        # --- Tab 1: Appearance & KiCad Style ---
        t_ui = QWidget()
        f_ui = QFormLayout(t_ui)
        self.theme_cb = QComboBox()
        self.theme_cb.addItems(["KiCad Dark", "KiCad Classic", "High Contrast"])
        self.theme_cb.setCurrentText(cfg.theme)
        f_ui.addRow("UI Theme:", self.theme_cb)

        self.mask_cb = QComboBox()
        self.mask_presets = {
            "Classic Green (#0d3b26)": "#0d3b26",
            "Matte Black (#15181c)": "#15181c",
            "Royal Blue (#0d284d)": "#0d284d",
            "Crimson Red (#4a1215)": "#4a1215",
            "Purple (#2b1442)": "#2b1442",
        }
        self.mask_cb.addItems(list(self.mask_presets.keys()))
        for label, hexv in self.mask_presets.items():
            if hexv.lower() == cfg.solder_mask_color.lower():
                self.mask_cb.setCurrentText(label)
        f_ui.addRow("PCB Solder Mask Color:", self.mask_cb)

        self.chk_grid = QCheckBox("Show 1mm / 5mm KiCad dot grid")
        self.chk_grid.setChecked(cfg.show_grid)
        f_ui.addRow(self.chk_grid)

        self.chk_silk = QCheckBox("Show Silkscreen & Component Outlines")
        self.chk_silk.setChecked(cfg.show_silkscreen)
        f_ui.addRow(self.chk_silk)

        self.chk_labels = QCheckBox("Show Reference Designators on Board")
        self.chk_labels.setChecked(cfg.show_labels)
        f_ui.addRow(self.chk_labels)

        self.heat_op = QDoubleSpinBox()
        self.heat_op.setRange(0.1, 1.0)
        self.heat_op.setSingleStep(0.05)
        self.heat_op.setValue(cfg.heatmap_opacity)
        f_ui.addRow("Thermal Heatmap Opacity:", self.heat_op)
        tabs.addTab(t_ui, "Appearance")

        # --- Tab 2: Deterministic Rules ---
        t_rules = QWidget()
        f_r = QFormLayout(t_rules)
        self.der_pass = self._dspin(1.0, 5.0, cfg.cap_derating_pass)
        self.der_warn = self._dspin(1.0, 5.0, cfg.cap_derating_warn)
        self.fb_pass = self._dspin(0.1, 15.0, cfg.fb_tolerance_pass_pct)
        self.dec_mm = self._dspin(1.0, 30.0, cfg.decoupling_default_max_mm)
        self.amp_dt = self._dspin(5.0, 60.0, cfg.ampacity_delta_t_c)
        self.min_amp = self._dspin(0.05, 5.0, cfg.min_signal_ampacity_a)
        self.z0_target = self._dspin(20.0, 120.0, cfg.target_impedance_ohm)
        self.thm_warn = self._dspin(35.0, 120.0, cfg.thermal_warn_c)
        self.thm_fail = self._dspin(45.0, 150.0, cfg.thermal_fail_c)
        self.i2c_bus_cap = self._dspin(1.0, 1000.0, cfg.i2c_bus_capacitance_pf)
        self.i2c_rise_limit = self._dspin(100.0, 5000.0, cfg.i2c_max_rise_time_ns)
        self.can_length_skew = self._dspin(0.1, 100.0, cfg.can_max_length_skew_mm)

        f_r.addRow("Capacitor Derating PASS (x rail):", self.der_pass)
        f_r.addRow("Capacitor Derating WARN (x rail):", self.der_warn)
        f_r.addRow("Feedback Divider Tolerance PASS (%):", self.fb_pass)
        f_r.addRow("Default Max Decoupling Distance (mm):", self.dec_mm)
        f_r.addRow("IPC-2152 Allowed Trace ΔT (°C):", self.amp_dt)
        f_r.addRow("Min Signal Track Ampacity (A):", self.min_amp)
        f_r.addRow("Target Single-Ended Impedance Z₀ (Ω):", self.z0_target)
        f_r.addRow("Thermal Hotspot WARN (°C):", self.thm_warn)
        f_r.addRow("Thermal Hotspot FAIL (°C):", self.thm_fail)
        f_r.addRow("I²C Bus Capacitance Estimate (pF):", self.i2c_bus_cap)
        f_r.addRow("I²C Maximum Rise Time (ns):", self.i2c_rise_limit)
        f_r.addRow("CAN Maximum Length Skew (mm):", self.can_length_skew)
        tabs.addTab(t_rules, "Verification Rules")

        # --- Tab 3: Physics & Thermal Simulation ---
        t_phy = QWidget()
        f_p = QFormLayout(t_phy)
        self.tamb = self._dspin(-20.0, 85.0, cfg.ambient_temp_c)
        self.spread = self._dspin(0.3, 3.0, cfg.copper_spreading_factor)
        self.vin_def = self._dspin(3.3, 100.0, cfg.default_input_voltage_v)
        self.grid_res = QSpinBox()
        self.grid_res.setRange(24, 96)
        self.grid_res.setValue(cfg.thermal_grid_res)
        self.anim_spd = self._dspin(0.2, 4.0, cfg.anim_speed)

        f_p.addRow("Ambient Temperature Tamb (°C):", self.tamb)
        f_p.addRow("Copper Heat Spreading Factor:", self.spread)
        f_p.addRow("Nominal Input Bus Voltage (V):", self.vin_def)
        f_p.addRow("Thermal Grid Resolution (cells):", self.grid_res)
        f_p.addRow("Current Flow Animation Speed:", self.anim_spd)
        tabs.addTab(t_phy, "Thermal & Physics")

        # --- Tab 4: Legends & Color Scales ---
        t_leg = QWidget()
        f_l = QFormLayout(t_leg)
        self.leg_thm_mode = QComboBox()
        self.leg_thm_mode.addItems(["auto", "limits", "manual"])
        self.leg_thm_mode.setCurrentText(cfg.legend_thermal_mode)
        self.leg_thm_min = self._dspin(-50.0, 250.0, cfg.legend_thermal_min_c)
        self.leg_thm_max = self._dspin(-40.0, 300.0, cfg.legend_thermal_max_c)

        self.leg_cur_mode = QComboBox()
        self.leg_cur_mode.addItems(["auto", "manual"])
        self.leg_cur_mode.setCurrentText(cfg.legend_current_mode)
        self.leg_cur_min = self._dspin(0.0, 500.0, cfg.legend_current_min_a_mm2)
        self.leg_cur_max = self._dspin(0.5, 500.0, cfg.legend_current_max_a_mm2)

        self.leg_imp_mode = QComboBox()
        self.leg_imp_mode.addItems(["target", "auto", "manual"])
        self.leg_imp_mode.setCurrentText(cfg.legend_impedance_mode)
        self.leg_imp_tol = self._dspin(1.0, 80.0, cfg.legend_impedance_tol_pct)
        self.leg_imp_min = self._dspin(1.0, 300.0, cfg.legend_impedance_min_ohm)
        self.leg_imp_max = self._dspin(5.0, 400.0, cfg.legend_impedance_max_ohm)
        self.leg_flow_min = self._dspin(0.01, 50.0, cfg.legend_flow_min_a)

        f_l.addRow("Thermal Scale Mode:", self.leg_thm_mode)
        f_l.addRow("Thermal Manual Min (°C):", self.leg_thm_min)
        f_l.addRow("Thermal Manual Max (°C):", self.leg_thm_max)
        f_l.addRow("Current Density Scale Mode:", self.leg_cur_mode)
        f_l.addRow("Current Density Manual Min (A/mm²):", self.leg_cur_min)
        f_l.addRow("Current Density Manual Max (A/mm²):", self.leg_cur_max)
        f_l.addRow("Impedance Z₀ Scale Mode:", self.leg_imp_mode)
        f_l.addRow("Impedance Target Tolerance (%):", self.leg_imp_tol)
        f_l.addRow("Impedance Manual Min (Ω):", self.leg_imp_min)
        f_l.addRow("Impedance Manual Max (Ω):", self.leg_imp_max)
        f_l.addRow("Animated Flow Min Current (A):", self.leg_flow_min)
        tabs.addTab(t_leg, "Legends & Scales")

        # --- Tab 5: Rail Load Currents (for Current Flow & Thermal) ---
        t_rails = QWidget()
        v_rails = QVBoxLayout(t_rails)
        v_rails.addWidget(QLabel("Configure simulated DC load currents (A) per power rail:"))
        nets = sorted(
            set(cfg.rail_currents_a)
            | (set(board.rail_voltages) | board.power_nets if board else set())
        )
        self.rail_table = QTableWidget(len(nets), 2)
        self.rail_table.setHorizontalHeaderLabels(["Power Rail Net", "Simulated Current (A)"])
        for row, net in enumerate(nets):
            ni = QTableWidgetItem(net)
            ni.setFlags(ni.flags() & ~Qt.ItemIsEditable)
            self.rail_table.setItem(row, 0, ni)
            self.rail_table.setItem(row, 1, QTableWidgetItem(f"{cfg.rail_currents_a.get(net, 0.5):.2f}"))
        self.rail_table.resizeColumnsToContents()
        v_rails.addWidget(self.rail_table)
        tabs.addTab(t_rails, "Rail Currents")

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @staticmethod
    def _dspin(lo: float, hi: float, val: float) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setValue(val)
        return s

    def apply(self):
        self.cfg.theme = self.theme_cb.currentText()
        self.cfg.solder_mask_color = self.mask_presets[self.mask_cb.currentText()]
        self.cfg.show_grid = self.chk_grid.isChecked()
        self.cfg.show_silkscreen = self.chk_silk.isChecked()
        self.cfg.show_labels = self.chk_labels.isChecked()
        self.cfg.heatmap_opacity = self.heat_op.value()

        self.cfg.cap_derating_pass = self.der_pass.value()
        self.cfg.cap_derating_warn = self.der_warn.value()
        self.cfg.fb_tolerance_pass_pct = self.fb_pass.value()
        self.cfg.decoupling_default_max_mm = self.dec_mm.value()
        self.cfg.ampacity_delta_t_c = self.amp_dt.value()
        self.cfg.min_signal_ampacity_a = self.min_amp.value()
        self.cfg.target_impedance_ohm = self.z0_target.value()
        self.cfg.thermal_warn_c = self.thm_warn.value()
        self.cfg.thermal_fail_c = self.thm_fail.value()
        self.cfg.i2c_bus_capacitance_pf = self.i2c_bus_cap.value()
        self.cfg.i2c_max_rise_time_ns = self.i2c_rise_limit.value()
        self.cfg.can_max_length_skew_mm = self.can_length_skew.value()

        self.cfg.ambient_temp_c = self.tamb.value()
        self.cfg.copper_spreading_factor = self.spread.value()
        self.cfg.default_input_voltage_v = self.vin_def.value()
        self.cfg.thermal_grid_res = self.grid_res.value()
        self.cfg.anim_speed = self.anim_spd.value()

        self.cfg.legend_thermal_mode = self.leg_thm_mode.currentText()
        self.cfg.legend_thermal_min_c = self.leg_thm_min.value()
        self.cfg.legend_thermal_max_c = self.leg_thm_max.value()
        self.cfg.legend_current_mode = self.leg_cur_mode.currentText()
        self.cfg.legend_current_min_a_mm2 = self.leg_cur_min.value()
        self.cfg.legend_current_max_a_mm2 = self.leg_cur_max.value()
        self.cfg.legend_impedance_mode = self.leg_imp_mode.currentText()
        self.cfg.legend_impedance_tol_pct = self.leg_imp_tol.value()
        self.cfg.legend_impedance_min_ohm = self.leg_imp_min.value()
        self.cfg.legend_impedance_max_ohm = self.leg_imp_max.value()
        self.cfg.legend_flow_min_a = self.leg_flow_min.value()

        for row in range(self.rail_table.rowCount()):
            net = self.rail_table.item(row, 0).text()
            try:
                self.cfg.rail_currents_a[net] = float(self.rail_table.item(row, 1).text())
            except ValueError:
                pass