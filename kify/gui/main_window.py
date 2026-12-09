import json
import traceback
from copy import deepcopy
from pathlib import Path
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPushButton, QSlider, QStatusBar, QTableWidget, QTableWidgetItem,
    QTabWidget, QTextEdit, QToolBar, QVBoxLayout, QWidget,
)

from ..config import KifyConfig, NET_CLASSES
from ..datasheet_db import DatasheetDB
from ..engine import export_report_csv, export_report_markdown
from ..kicad_parser import parse_kicad_pcb
from ..models import (
    BoardModel,
    CheckResult,
    Component,
    import_measured_csv,
    load_project_db,
    save_project_db,
)
from ..netlist import (
    SchematicNetlist,
    apply_schematic_netlist,
    compare_board_netlist,
    load_schematic_netlist,
)
from ..physics import scaled_comp_power
from ..profiles import ProfileComparison, SimulationProfileStore, compare_profiles
from ..project import apply_kicad_project, find_companion_project, load_kicad_project
from ..report import build_report_html, calculate_board_score, write_report_pdf
from ..simulation import SimulationCache, SimulationSnapshot, run_board_simulation
from ..spice import run_ngspice_simulation
from ..signal_sim import (
    PacketTraceReport,
    StressEvent,
    classify_net,
    simulated_net_current_a,
    simulate_signal_packet,
)
from .board_2d import Board2DWidget
from .board_3d import Board3DWidget
from .dialogs import ComponentInspectorDialog, LegendSettingsDialog, SettingsDialog
from .plots_tab import SimulationAndProofsTab
from .theme import get_stylesheet


class _WorkerSignals(QObject):
    finished = Signal(str, object, str)


class _SimulationTask(QRunnable):
    def __init__(self, key: str, board: BoardModel, db: DatasheetDB, cfg: KifyConfig):
        super().__init__()
        self.key = key
        self.board = board
        self.db = db
        self.cfg = cfg
        self.signals = _WorkerSignals()

    def run(self):
        try:
            snapshot = run_board_simulation(self.board, self.db, self.cfg)
        except Exception:
            self.signals.finished.emit(self.key, None, traceback.format_exc())
        else:
            self.signals.finished.emit(self.key, snapshot, "")


class _ProfileComparisonTask(QRunnable):
    def __init__(
        self,
        board: BoardModel,
        db: DatasheetDB,
        cfg: KifyConfig,
        store: SimulationProfileStore,
        names: list[str],
        cache: SimulationCache,
    ):
        super().__init__()
        self.board = board
        self.db = db
        self.cfg = cfg
        self.store = store
        self.names = names
        self.cache = cache
        self.signals = _WorkerSignals()

    def run(self):
        try:
            result = compare_profiles(
                self.board, self.db, self.cfg, self.store, self.names, self.cache
            )
        except Exception:
            self.signals.finished.emit("", None, traceback.format_exc())
        else:
            self.signals.finished.emit("", result, "")


class MainWindow(QMainWindow):
    def __init__(self, datasheets_dir: Path, config_path: Path):
        super().__init__()
        self.config_path = config_path
        self.cfg = KifyConfig.load(config_path)
        self.db = DatasheetDB(datasheets_dir)
        self.board: BoardModel | None = None
        self.results: list[CheckResult] = []
        self.stress_events: list[StressEvent] = []
        self.latest_signal_report: PacketTraceReport | None = None
        self.schematic_netlist: SchematicNetlist | None = None
        self.layer_checks: dict[str, QCheckBox] = {}
        self.profile_store: SimulationProfileStore | None = None
        self.simulation_cache = SimulationCache()
        self.simulation_pool = QThreadPool(self)
        self.simulation_pool.setMaxThreadCount(2)
        self.pending_simulations: set[str] = set()
        self.active_simulation_key: str | None = None
        self.run_button: QPushButton | None = None

        self.setWindowTitle("KiFy v0.3 — KiCad Multi-Layer Verifier, Impedance & Thermal Studio")
        self.resize(1500, 880)
        self._build_ui()
        self.setStyleSheet(get_stylesheet(self.cfg.theme))

    def _build_ui(self):
        # --- Menu Bar ---
        mb = self.menuBar()
        m_file = mb.addMenu("&File")
        a_open = QAction("Open Project / PCB...", self); a_open.setShortcut("Ctrl+O"); a_open.triggered.connect(self.load_pcb)
        a_save = QAction("Save Sidecar KiFy.json", self); a_save.setShortcut("Ctrl+S"); a_save.triggered.connect(self.save_sidecar)
        a_leg = QAction("Legend & Color Scales...", self); a_leg.triggered.connect(self.open_legend_settings)
        a_cfg = QAction("Settings...", self); a_cfg.setShortcut("Ctrl+,"); a_cfg.triggered.connect(self.open_settings)
        a_netlist = QAction("Import Schematic Netlist...", self); a_netlist.triggered.connect(self.import_schematic_netlist)
        a_lab_csv = QAction("Import Lab Measurements (CSV)...", self); a_lab_csv.triggered.connect(self.import_lab_measurements)
        m_file.addActions([a_open, a_save, a_netlist, a_lab_csv, a_leg, a_cfg])

        m_exp = mb.addMenu("&Export")
        for label, fn in (
            ("Export Board Summary (PDF)", self.export_pdf),
            ("Export Report + Proofs (Markdown .md)", self.export_md),
            ("Export Report (CSV)", self.export_csv),
            ("Export 2D PCB View (PNG)", lambda: self._export_widget_png(self.board_2d, "kify_2d.png")),
            ("Export 3D View (PNG)", lambda: self._export_widget_png(self.board_3d, "kify_3d.png")),
            ("Export Thermal Plot (PNG)", lambda: self._export_widget_png(self.sim_tab.canvas, "kify_thermal_plot.png")),
        ):
            act = QAction(label, self); act.triggered.connect(fn); m_exp.addAction(act)

        # --- Top Toolbar ---
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)

        b_open = QPushButton("Open Project / PCB"); b_open.setObjectName("primary"); b_open.clicked.connect(self.load_pcb)
        b_run = QPushButton("Run Simulation (OK)"); b_run.clicked.connect(self.run_all)
        self.run_button = b_run
        b_save = QPushButton("Save KiFy.json"); b_save.clicked.connect(self.save_sidecar)
        b_fit = QPushButton("Fit View"); b_fit.clicked.connect(lambda: self.board_2d.fit_board())
        for w in (b_open, b_run, b_save, b_fit):
            tb.addWidget(w)

        tb.addSeparator()
        tb.addWidget(QLabel(" 2D: "))
        self.mode_2d_cb = QComboBox()
        self.mode_2d_cb.addItems(["Standard KiCad", "Impedance (Z₀ Ω)", "Current Density", "Thermal Heatmap", "Animated Current Flow", "Verification Status"])
        self.mode_2d_cb.currentTextChanged.connect(lambda t: (setattr(self.board_2d, "view_mode", t), self.board_2d.update()))
        tb.addWidget(self.mode_2d_cb)

        tb.addWidget(QLabel("  Grid: "))
        self.grid_cb = QComboBox()
        self.grid_cb.addItems(["0.5 mm", "1.0 mm", "2.54 mm", "5.0 mm"])
        self.grid_cb.setCurrentText(f"{self.cfg.grid_mm} mm")
        self.grid_cb.currentTextChanged.connect(self._on_grid_changed)
        tb.addWidget(self.grid_cb)

        tb.addWidget(QLabel("  3D: "))
        self.mode_3d_cb = QComboBox()
        self.mode_3d_cb.addItems(["3D Standard", "3D Thermal", "3D Impedance", "3D Current Flow"])
        self.mode_3d_cb.currentTextChanged.connect(lambda t: (setattr(self.board_3d, "render_mode", t), self.board_3d.update()))
        tb.addWidget(self.mode_3d_cb)

        tb.addSeparator()
        b_leg = QPushButton("Legend Scale..."); b_leg.clicked.connect(self.open_legend_settings); tb.addWidget(b_leg)
        b_cfg = QPushButton("Settings"); b_cfg.clicked.connect(self.open_settings); tb.addWidget(b_cfg)
        self.lbl_summary = QLabel("No board loaded")
        self.lbl_summary.setToolTip(
            "Heuristic board screening score (0–100), based on failed checks, warnings, "
            "stress events, and temperature above the warning limit. Not a certification."
        )
        self.lbl_summary.setStyleSheet("padding: 4px 10px; font-weight: bold;")
        tb.addWidget(self.lbl_summary)

        # --- Central Tabs ---
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        self.board_2d = Board2DWidget(self.cfg)
        self.board_2d.cursorMoved.connect(lambda x, y, info: self.status.showMessage(f"X: {x:7.2f} mm   Y: {y:7.2f} mm   |   {info}"))
        self.board_2d.componentInspected.connect(self._update_inspector)
        self.board_2d.legendConfigureRequested.connect(self.open_legend_settings)
        self.tabs.addTab(self.board_2d, "1. 2D Multi-Layer PCB")

        w_3d = QWidget()
        v_3d = QVBoxLayout(w_3d); v_3d.setContentsMargins(0, 0, 0, 0)
        bar_3d = QHBoxLayout(); bar_3d.setContentsMargins(8, 6, 8, 4)
        for pr in ("Top", "Front / Side", "Bottom", "Isometric 3D", "Exploded Stackup"):
            b = QPushButton(pr); b.clicked.connect(lambda _=False, p=pr: self._apply_3d_preset(p)); bar_3d.addWidget(b)
        bar_3d.addWidget(QLabel("  Explode:"))
        self.explode_sl = QSlider(Qt.Horizontal); self.explode_sl.setRange(0, 220); self.explode_sl.setFixedWidth(160)
        self.explode_sl.valueChanged.connect(lambda v: (setattr(self.board_3d, "explode_mm", v / 10.0), self.board_3d.update()))
        bar_3d.addWidget(self.explode_sl); bar_3d.addStretch()
        v_3d.addLayout(bar_3d)
        self.board_3d = Board3DWidget(self.cfg)
        self.board_3d.componentInspected.connect(self._update_inspector)
        self.board_3d.legendConfigureRequested.connect(self.open_legend_settings)
        v_3d.addWidget(self.board_3d, 1)
        self.tabs.addTab(w_3d, "2. 3D & Exploded Stackup")

        self.sim_tab = SimulationAndProofsTab(self.cfg)
        self.sim_tab.simulationChanged.connect(self.run_all)
        self.sim_tab.exportPlotRequested.connect(lambda: self._export_widget_png(self.sim_tab.canvas, "kify_thermal_plot.png"))
        self.sim_tab.canvas.componentHovered.connect(self._update_inspector)
        self.tabs.addTab(self.sim_tab, "3. Simulation, Plots & Proofs")

        w_comp = QWidget()
        v_comp = QVBoxLayout(w_comp)
        comp_bar = QHBoxLayout()
        self.comp_filter = QLineEdit()
        self.comp_filter.setPlaceholderText("Filter Ref, Value, Category, Net... (Click=Locate, Double-click=Edit)")
        self.comp_filter.textChanged.connect(self._populate_components)
        comp_bar.addWidget(self.comp_filter, 1)
        b_locate_comp = QPushButton("Locate Selected on PCB")
        b_locate_comp.clicked.connect(self._locate_selected_component)
        comp_bar.addWidget(b_locate_comp)
        b_import_lab = QPushButton("Import Lab CSV...")
        b_import_lab.clicked.connect(self.import_lab_measurements)
        comp_bar.addWidget(b_import_lab)
        v_comp.addLayout(comp_bar)
        self.comp_table = QTableWidget(0, 10)
        self.comp_table.setAlternatingRowColors(True)
        self.comp_table.setHorizontalHeaderLabels(["Vis", "Ref", "Value", "Category", "Vmax", "P_sim (W)", "T_sim (°C)", "Lab V / T", "Layer", "Pins"])
        self.comp_table.cellClicked.connect(self._on_comp_table_clicked)
        self.comp_table.cellDoubleClicked.connect(self._open_comp_inspector)
        v_comp.addWidget(self.comp_table)
        self.tabs.addTab(w_comp, "4. Components & Pins")

        w_res = QWidget()
        v_res = QVBoxLayout(w_res)
        res_bar = QHBoxLayout()
        res_bar.addWidget(QLabel("Double-click any row to jump to the target component or net in the 2D PCB view."))
        res_bar.addStretch()
        b_locate_res = QPushButton("Locate Target on PCB")
        b_locate_res.clicked.connect(self._locate_selected_result)
        res_bar.addWidget(b_locate_res)
        v_res.addLayout(res_bar)
        self.res_table = QTableWidget(0, 6)
        self.res_table.setAlternatingRowColors(True)
        self.res_table.setHorizontalHeaderLabels(["Status", "Rule", "Target", "Check", "Measured", "Expected / Details"])
        self.res_table.cellDoubleClicked.connect(lambda row, _col: self._cross_probe_result_row(row))
        v_res.addWidget(self.res_table)
        self.tabs.addTab(w_res, "5. Verification Report")

        w_signal = QWidget()
        v_signal = QVBoxLayout(w_signal)
        signal_controls = QHBoxLayout()
        signal_controls.addWidget(QLabel("Net class test:"))
        self.signal_protocol_cb = QComboBox()
        self.signal_protocol_cb.addItems(["I2C", "UART", "CAN", "PWM", "USB", "WATCHDOG"])
        signal_controls.addWidget(self.signal_protocol_cb)
        signal_controls.addWidget(QLabel("Sample:"))
        self.signal_payload = QLineEdit("KiFy-0xA5")
        signal_controls.addWidget(self.signal_payload, 1)
        self.signal_run_btn = QPushButton("Run Static Signal Check")
        self.signal_run_btn.clicked.connect(self._run_signal_test)
        signal_controls.addWidget(self.signal_run_btn)
        v_signal.addLayout(signal_controls)
        v_signal.addWidget(QLabel(
            "This is a PCB/netlist heuristic (pull-ups, termination, protection and connectivity); "
            "it does not transmit or electrically receive packets on hardware."
        ))
        self.signal_report = QTextEdit()
        self.signal_report.setReadOnly(True)
        self.signal_report.setPlaceholderText("Run a protocol check to inspect assigned nets and likely receiver issues.")
        v_signal.addWidget(self.signal_report, 1)
        v_signal.addWidget(QLabel("<b>Potential failure screening at the current operating point</b>"))
        self.stress_table = QTableWidget(0, 4)
        self.stress_table.setHorizontalHeaderLabels(["Order*", "Component", "Severity", "Estimated trigger"])
        self.stress_table.setAlternatingRowColors(True)
        self.stress_table.cellDoubleClicked.connect(lambda row, _col: self._cross_probe_stress_row(row))
        v_signal.addWidget(self.stress_table, 1)
        v_signal.addWidget(QLabel(
            "*Approximate screening only. Voltage thresholds are comparable only for voltage-driven failures; "
            "current and thermal events are independent conditions."
        ))
        self.tabs.addTab(w_signal, "6. Signal & Failure Analysis")

        w_netlist = QWidget()
        v_netlist = QVBoxLayout(w_netlist)
        netlist_controls = QHBoxLayout()
        b_netlist = QPushButton("Import KiCad Schematic / XML Netlist")
        b_netlist.clicked.connect(self.import_schematic_netlist)
        netlist_controls.addWidget(b_netlist)
        self.netlist_source_label = QLabel("No schematic netlist imported")
        netlist_controls.addWidget(self.netlist_source_label, 1)
        v_netlist.addLayout(netlist_controls)
        self.netlist_power_view = QTextEdit()
        self.netlist_power_view.setReadOnly(True)
        self.netlist_power_view.setPlaceholderText(
            "Import a KiCad schematic or XML netlist to compare schematic pins with PCB pads "
            "and inspect configured power-net loads."
        )
        v_netlist.addWidget(self.netlist_power_view, 1)
        self.netlist_diff_table = QTableWidget(0, 5)
        self.netlist_diff_table.setHorizontalHeaderLabels(
            ["Status", "Reference / Pin", "Schematic Net", "PCB Net", "Details"]
        )
        self.netlist_diff_table.setAlternatingRowColors(True)
        self.netlist_diff_table.cellDoubleClicked.connect(lambda row, _col: self._cross_probe_netlist_row(row))
        v_netlist.addWidget(self.netlist_diff_table, 1)
        self.tabs.addTab(w_netlist, "7. Schematic Netlist")

        w_spice = QWidget()
        v_spice = QVBoxLayout(w_spice)
        spice_controls = QHBoxLayout()
        b_spice = QPushButton("Run KiCad Schematic / SPICE Netlist")
        b_spice.clicked.connect(self.run_spice_simulation)
        spice_controls.addWidget(b_spice)
        spice_controls.addWidget(QLabel("Operating-point results and simulator diagnostics appear below."))
        v_spice.addLayout(spice_controls)
        v_spice.addWidget(QLabel(
            "Requires ngspice; schematic symbols need valid SPICE models. Only run trusted local files."
        ))
        self.spice_output = QTextEdit()
        self.spice_output.setReadOnly(True)
        self.spice_output.setPlaceholderText("Choose a KiCad schematic or SPICE netlist to run an operating-point simulation.")
        v_spice.addWidget(self.spice_output, 1)
        self.tabs.addTab(w_spice, "8. ngspice")

        w_profiles = QWidget()
        v_profiles = QVBoxLayout(w_profiles)
        profile_save_row = QHBoxLayout()
        self.profile_name = QLineEdit()
        self.profile_name.setPlaceholderText("Profile name (e.g. 5V rail, 10h)")
        profile_save_row.addWidget(self.profile_name, 1)
        self.profile_save_btn = QPushButton("Save Current Conditions")
        self.profile_save_btn.clicked.connect(self._save_simulation_profile)
        profile_save_row.addWidget(self.profile_save_btn)
        v_profiles.addLayout(profile_save_row)
        self.profile_list = QListWidget()
        self.profile_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.profile_list.itemClicked.connect(lambda item: self.profile_name.setText(item.text()))
        v_profiles.addWidget(self.profile_list, 1)
        profile_actions = QHBoxLayout()
        self.profile_load_btn = QPushButton("Load Selected")
        self.profile_load_btn.clicked.connect(self._load_simulation_profile)
        self.profile_compare_btn = QPushButton("Compare Selected (2+)")
        self.profile_compare_btn.clicked.connect(self._compare_simulation_profiles)
        profile_actions.addWidget(self.profile_load_btn)
        profile_actions.addWidget(self.profile_compare_btn)
        v_profiles.addLayout(profile_actions)
        self.profile_report = QTextEdit()
        self.profile_report.setReadOnly(True)
        self.profile_report.setPlaceholderText(
            "Compare saved operating points, thermal peaks, verification counts, and first estimated stress events."
        )
        v_profiles.addWidget(self.profile_report, 1)
        self.tabs.addTab(w_profiles, "9. Simulation Profiles")
        self._set_profile_controls_enabled(False)

        # --- Right Dock 1: Authentic KiCad Appearance Panel ---
        dock_app = QDockWidget("Appearance (KiCad)", self)
        app_tabs = QTabWidget()

        t_lay = QWidget(); vl = QVBoxLayout(t_lay)
        prow = QHBoxLayout()
        for nm, md in (("All", "all"), ("Top", "top"), ("Bot", "bot")):
            b = QPushButton(nm); b.clicked.connect(lambda _=False, m=md: self._set_layer_preset(m)); prow.addWidget(b)
        vl.addLayout(prow)
        self.chk_flip = QCheckBox("Flip Board (Bottom View)")
        self.chk_flip.toggled.connect(lambda s: (setattr(self.board_2d, "flip_bottom", s), self.board_2d.update()))
        vl.addWidget(self.chk_flip)
        vl.addWidget(QLabel("Active layer (hover priority):"))
        self.active_layer_cb = QComboBox()
        self.active_layer_cb.currentTextChanged.connect(self._set_active_layer)
        vl.addWidget(self.active_layer_cb)
        vl.addWidget(QLabel("<b>Copper Layers:</b>"))
        self.layer_box = QVBoxLayout(); vl.addLayout(self.layer_box)
        vl.addWidget(QLabel("<b>Board Layers:</b>"))
        for lbl, attr in (("3D Bodies", "show_3d_bodies"), ("Filled Zones", "show_zones"), ("Pads", "show_pads"), ("Vias", "show_vias"), ("Silkscreen", "show_silkscreen"), ("Ref Labels", "show_labels"), ("CAD Grid", "show_grid")):
            chk = QCheckBox(lbl); chk.setChecked(getattr(self.cfg, attr))
            chk.toggled.connect(lambda st, a=attr: (setattr(self.cfg, a, st), self.board_2d.update(), self.board_3d.update()))
            vl.addWidget(chk)
        vl.addStretch()
        app_tabs.addTab(t_lay, "Layers")

        t_obj = QWidget(); vo = QVBoxLayout(t_obj)
        vo.addWidget(QLabel("Zone Fill Opacity:"))
        sl_zo = QSlider(Qt.Horizontal); sl_zo.setRange(5, 95); sl_zo.setValue(int(self.cfg.zone_opacity * 100))
        sl_zo.valueChanged.connect(lambda v: (setattr(self.cfg, "zone_opacity", v / 100.0), self.board_2d.update()))
        vo.addWidget(sl_zo)
        vo.addWidget(QLabel("<b>Show / Hide Components:</b>"))
        self.obj_list = QListWidget()
        self.obj_list.itemChanged.connect(self._on_obj_visibility_changed)
        vo.addWidget(self.obj_list)
        app_tabs.addTab(t_obj, "Objects")

        t_net = QWidget(); vn = QVBoxLayout(t_net)
        self.net_search = QLineEdit(); self.net_search.setPlaceholderText("Filter nets...")
        self.net_search.textChanged.connect(self._populate_nets)
        vn.addWidget(self.net_search)
        self.net_list = QListWidget()
        self.net_list.itemClicked.connect(self._select_net)
        vn.addWidget(self.net_list)
        self.net_class_cb = QComboBox()
        self.net_class_cb.addItems(NET_CLASSES)
        vn.addWidget(QLabel("Selected net class:"))
        vn.addWidget(self.net_class_cb)
        b_assign_class = QPushButton("Assign Class to Selected Net")
        b_assign_class.clicked.connect(self._assign_net_class)
        vn.addWidget(b_assign_class)
        app_tabs.addTab(t_net, "Nets")

        dock_app.setWidget(app_tabs)
        self.addDockWidget(Qt.RightDockWidgetArea, dock_app)

        # --- Right Dock 2: Live Component Inspector ---
        dock_insp = QDockWidget("Component Inspector", self)
        self.insp_text = QTextEdit()
        self.insp_text.setReadOnly(True)
        self.insp_text.setMaximumHeight(240)
        self.insp_text.setStyleSheet("font-family: Monospace; font-size: 11px;")
        self.insp_text.setPlainText("Hover or click any component in 2D / 3D / Plot to inspect temperature, power, ratings & full pinout.")
        dock_insp.setWidget(self.insp_text)
        self.addDockWidget(Qt.RightDockWidgetArea, dock_insp)

        self.status = QStatusBar(); self.setStatusBar(self.status)
        self.status.showMessage("Ready — Open .kicad_pro or .kicad_pcb | Click Legend to configure scale")

    def _on_grid_changed(self, text: str):
        try:
            self.cfg.grid_mm = float(text.split()[0])
            self.board_2d.update()
        except ValueError:
            pass

    def _update_inspector(self, comp: Component | None):
        if not comp or not self.board:
            return
        thermal = self.board.thermal
        t_c = thermal.comp_temps.get(comp.ref, self.cfg.ambient_temp_c) if thermal else 0.0
        p_w = scaled_comp_power(comp, self.cfg.sim_vin_v, self.cfg.sim_iload_a)
        junction_temp = (
            thermal.comp_junction_temps_c.get(comp.ref) if thermal else None
        )
        junction_line = (
            f"Estimated junction: {junction_temp:.1f} ± "
            f"{thermal.comp_temp_uncertainty_c.get(comp.ref, 0.0):.1f} °C"
            if junction_temp is not None and thermal is not None
            else "Estimated junction: unavailable (thermal resistance not set)"
        )
        power_nets = {
            pin.net for pin in comp.pins
            if pin.net and classify_net(pin.net, self.board, self.cfg) == "POWER_FLAG"
        }
        net_i = max(
            ((net, simulated_net_current_a(net, self.board, self.cfg)) for net in power_nets),
            key=lambda item: item[1],
            default=("signal", 0.02),
        )
        lab_line = ""
        if comp.measured_voltage_v is not None or comp.measured_temp_c is not None:
            lv = f"{comp.measured_voltage_v:.2f} V" if comp.measured_voltage_v is not None else "-"
            lt = f"{comp.measured_temp_c:.1f} °C" if comp.measured_temp_c is not None else "-"
            lab_line = f"Lab Meas : V={lv}  |  T={lt}\n"
        pins = "\n".join(f"  Pin {p.number:>2s} ({p.name or '-'}) [{p.role}] -> {p.net or 'NC'}" for p in comp.pins[:16])
        more = f"\n  ... +{len(comp.pins)-16} more pins" if len(comp.pins) > 16 else ""
        self.insp_text.setPlainText(
            f"{comp.ref}  —  {comp.value}\n"
            f"Category : {comp.category}  |  Layer: {comp.layer}\n"
            f"Sim Temp : {t_c:.1f} °C  |  Power: {p_w:.3f} W  |  Power-net I≈{net_i[1]:.2f} A ({net_i[0]})\n"
            f"{lab_line}"
            f"{junction_line}  |  Rθ={comp.thermal_resistance_c_per_w or '-'} °C/W  |  Tj max={comp.max_junction_temp_c or '-'} °C\n"
            f"Operating: Vin={self.cfg.sim_vin_v:.1f} V, Iload={self.cfg.sim_iload_a:.1f} A, "
            f"runtime={self.cfg.sim_duration_min / 60.0:.1f} h\n"
            f"V_rating : {comp.voltage_rating_v or '-'} V  |  Size: {comp.bbox_w:.1f}×{comp.bbox_h:.1f} mm\n"
            f"Footprint: {comp.footprint}\n"
            f"Pins ({len(comp.pins)}):\n{pins}{more}"
        )

    def _rebuild_layer_panel(self):
        while self.layer_box.count():
            item = self.layer_box.takeAt(0)
            if item is None:
                break
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.layer_checks.clear()
        if not self.board:
            return
        self.active_layer_cb.blockSignals(True)
        self.active_layer_cb.clear()
        self.active_layer_cb.addItems(self.board.copper_layers)
        if self.board_2d.active_layer in self.board.copper_layers:
            self.active_layer_cb.setCurrentText(self.board_2d.active_layer)
        elif self.board.copper_layers:
            self.active_layer_cb.setCurrentIndex(0)
        self.active_layer_cb.blockSignals(False)
        if self.active_layer_cb.currentText():
            self.board_2d.active_layer = self.active_layer_cb.currentText()
        for lname in self.board.copper_layers:
            th_um = self.board.copper_thickness_mm.get(lname, 0.035) * 1000
            chk = QCheckBox(f"■ {lname}  ({th_um:.0f} µm)")
            chk.setChecked(True)
            chk.setStyleSheet(f"QCheckBox {{ color: {self.cfg.layer_colors.get(lname, '#e6edf3')}; font-weight: bold; }}")
            chk.toggled.connect(self._sync_layers)
            chk.clicked.connect(lambda _checked, name=lname: self._activate_layer_from_checkbox(name))
            self.layer_box.addWidget(chk)
            self.layer_checks[lname] = chk
        self._sync_layers()

    def _sync_layers(self):
        vis = {n for n, c in self.layer_checks.items() if c.isChecked()}
        for name, checkbox in self.layer_checks.items():
            color = self.cfg.layer_colors.get(name, "#e6edf3")
            active = name == self.board_2d.active_layer
            checkbox.setStyleSheet(
                f"QCheckBox {{ color: {color}; font-weight: bold; "
                f"background-color: {'#26374a' if active else 'transparent'}; "
                f"border: {'1px solid #58a6ff' if active else '1px solid transparent'}; padding: 2px; }}"
            )
        self.board_2d.visible_layers = vis
        self.board_3d.visible_layers = vis
        self.board_2d.update(); self.board_3d.update()

    def _set_active_layer(self, layer: str):
        if not layer:
            return
        self.board_2d.active_layer = layer
        self._sync_layers()
        if self.board and self.board_2d.selected_ref:
            self._update_inspector(self.board.components.get(self.board_2d.selected_ref))

    def _activate_layer_from_checkbox(self, layer: str):
        if self.active_layer_cb.currentText() != layer:
            self.active_layer_cb.setCurrentText(layer)

    def _set_layer_preset(self, mode: str):
        for n, c in self.layer_checks.items():
            c.setChecked(True if mode == "all" else (n == "F.Cu" if mode == "top" else n == "B.Cu"))
        self.chk_flip.setChecked(mode == "bot")
        if mode == "top" and "F.Cu" in self.board_2d.visible_layers:
            self.active_layer_cb.setCurrentText("F.Cu")
        elif mode == "bot" and "B.Cu" in self.board_2d.visible_layers:
            self.active_layer_cb.setCurrentText("B.Cu")

    def _apply_3d_preset(self, preset: str):
        self.board_3d.set_preset(preset)
        self.explode_sl.blockSignals(True); self.explode_sl.setValue(int(self.board_3d.explode_mm * 10)); self.explode_sl.blockSignals(False)

    def _populate_objects(self):
        self.obj_list.blockSignals(True)
        self.obj_list.clear()
        if self.board:
            for ref in sorted(self.board.components):
                c = self.board.components[ref]
                it = QListWidgetItem(f"{ref} ({c.value[:18]})")
                it.setData(Qt.UserRole, ref)
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if c.visible else Qt.Unchecked)
                self.obj_list.addItem(it)
        self.obj_list.blockSignals(False)

    def _on_obj_visibility_changed(self, item: QListWidgetItem):
        if not self.board:
            return
        ref = item.data(Qt.UserRole)
        if ref in self.board.components:
            self.board.components[ref].visible = (item.checkState() == Qt.Checked)
            self.board_2d.update(); self.board_3d.update()

    def _populate_nets(self):
        self.net_list.clear(); self.net_list.addItem("(None)")
        if not self.board:
            return
        q = self.net_search.text().strip().lower()
        nets = sorted(
            {tr.net for tr in self.board.tracks if tr.net}
            | {zone.net for zone in self.board.zones if zone.net}
            | set(self.board.rail_voltages)
            | self.board.power_nets
        )
        for n in nets:
            if not q or q in n.lower():
                self.net_list.addItem(n)

    def _select_net(self, item: QListWidgetItem):
        net = item.text()
        target = None if net == "(None)" else net
        self.board_2d.highlighted_net = target
        self.board_3d.highlighted_net = target
        self.board_2d.update()
        self.board_3d.update()
        if target is not None:
            self.net_class_cb.setCurrentText(self.cfg.net_classes.get(target, "AUTO"))

    def _assign_net_class(self):
        selected = self.net_list.currentItem()
        if not selected or selected.text() == "(None)":
            QMessageBox.information(self, "Net Class", "Select a net before assigning a class.")
            return
        net, net_class = selected.text(), self.net_class_cb.currentText()
        if net_class == "AUTO":
            self.cfg.net_classes.pop(net, None)
        else:
            self.cfg.net_classes[net] = net_class
        self.run_all()
        if self.board:
            self.save_sidecar()

    def _run_signal_test(self):
        if not self.board:
            QMessageBox.information(self, "Signal Check", "Open a PCB before running a signal check.")
            return
        report = simulate_signal_packet(
            self.board, self.cfg, self.signal_protocol_cb.currentText(), self.signal_payload.text().strip()
        )
        self.latest_signal_report = report
        self.board_2d.packet_nets = report.active_nets
        self.board_2d.update()
        self.signal_report.setPlainText(report.summary_text)
        self.status.showMessage(f"Static {report.protocol} check: {report.rx_status}", 5000)

    def import_lab_measurements(self):
        if not self.board:
            QMessageBox.information(self, "Lab Measurements", "Open a project or PCB before importing lab measurements.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Lab Measurements CSV",
            "",
            "CSV Files (*.csv);;All Files (*)",
        )
        if not path:
            return
        try:
            updated = import_measured_csv(self.board, Path(path))
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "CSV Import Failed", str(exc))
            return
        if updated == 0:
            QMessageBox.warning(
                self,
                "No Matching Components",
                "No matching component references were found. Expected CSV headers: ref,voltage_v,temp_c",
            )
            return
        self.run_all()
        self.save_sidecar()
        self.status.showMessage(f"Imported lab measurements for {updated} component(s).", 6000)

    def import_schematic_netlist(self):
        if not self.board:
            QMessageBox.information(self, "Schematic Netlist", "Open a PCB before importing a schematic netlist.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import KiCad Schematic or XML Netlist",
            "",
            "KiCad schematic/netlist (*.kicad_sch *.xml *.net)",
        )
        if not path:
            return
        try:
            netlist = load_schematic_netlist(Path(path))
            apply_schematic_netlist(self.board, netlist, self.cfg)
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.critical(self, "Netlist Import Failed", str(exc))
            return
        self.schematic_netlist = netlist
        self.netlist_source_label.setText(Path(netlist.source).name)
        self._populate_netlist_report()
        self._populate_nets()
        self.run_all()
        self.save_sidecar()

    def _populate_netlist_report(self):
        if not self.board or not self.schematic_netlist:
            return
        differences = compare_board_netlist(self.board)
        rails = []
        for net in sorted(self.board.power_nets | set(self.board.rail_voltages)):
            voltage = self.board.rail_voltages.get(net)
            current = simulated_net_current_a(net, self.board, self.cfg)
            members = sorted({
                ref for ref, comp in self.board.components.items()
                if any(pin.net == net for pin in comp.pins)
            })
            voltage_text = f"{voltage:.2f} V" if voltage is not None else "voltage unknown"
            drop_text = f", IR drop={self.board.rail_ir_drop_v[net]*1000:.1f} mV" if net in self.board.rail_ir_drop_v else ""
            rails.append(
                f"{net}: {voltage_text}, configured current≈{current:.2f} A{drop_text}, "
                f"PCB loads: {', '.join(members) or 'none'}"
            )
        sheets_line = (
            f"Hierarchical sheets ({len(self.schematic_netlist.hierarchical_sheets)}): "
            + ", ".join(self.schematic_netlist.hierarchical_sheets)
            if self.schematic_netlist.hierarchical_sheets
            else "Hierarchical sheets: root only"
        )
        self.netlist_power_view.setPlainText(
            f"Imported: {self.schematic_netlist.source}\n"
            f"{sheets_line}\n"
            f"Schematic nets: {len(self.schematic_netlist.nets)} | "
            f"PCB/netlist pin differences: {len(differences)}\n\n"
            "Power-net connectivity summary (configured currents & nodal IR-drop):\n"
            + ("\n".join(rails) if rails else "No power nets identified.")
        )
        self.netlist_diff_table.setRowCount(len(differences))
        for row, diff in enumerate(differences):
            values = [
                diff.status,
                f"{diff.ref}.{diff.pin}",
                diff.schematic_net or "Not connected",
                diff.pcb_net or "Not connected",
                "Double-click to locate on PCB",
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self.netlist_diff_table.setItem(row, col, item)
        self.netlist_diff_table.resizeColumnsToContents()

    def run_spice_simulation(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Run ngspice",
            "",
            "KiCad schematic / SPICE (*.kicad_sch *.cir *.sp *.spice)",
        )
        if not path:
            return
        confirmation = QMessageBox.question(
            self,
            "Run trusted SPICE input?",
            "SPICE files may contain executable control commands. Continue only with a file you trust.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if confirmation != QMessageBox.Yes:
            return
        try:
            result = run_ngspice_simulation(Path(path))
        except (OSError, RuntimeError, ValueError) as exc:
            self.spice_output.setPlainText(str(exc))
            QMessageBox.critical(self, "SPICE Simulation Failed", str(exc))
            return
        values = [
            f"Input: {result.source}",
            f"Simulator: {result.simulator}",
            "",
            "Parsed node voltages:",
            *(f"  {name}: {voltage:.6g} V" for name, voltage in sorted(result.node_voltages_v.items())),
            "Parsed device currents:",
            *(f"  {name}: {current:.6g} A" for name, current in sorted(result.device_currents_a.items())),
            "",
            "ngspice output:",
            result.output,
        ]
        self.spice_output.setPlainText("\n".join(values))

    def load_pcb(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open KiCad Project or PCB",
            "",
            "KiCad Project or PCB (*.kicad_pro *.kicad_pcb);;KiCad Project (*.kicad_pro);;KiCad PCB (*.kicad_pcb)",
        )
        if not path:
            return
        selected = Path(path)
        try:
            project = None
            if selected.suffix.lower() == ".kicad_pro":
                project = load_kicad_project(selected)
                pcb_path = project.pcb_path
            else:
                pcb_path = selected
                pro_path = find_companion_project(pcb_path)
                if pro_path:
                    project = load_kicad_project(pro_path)

            self.board = parse_kicad_pcb(pcb_path, self.db, self.cfg)
            self.board_2d.packet_nets.clear()
            self.board_2d.highlighted_net = None
            self.board_3d.highlighted_net = None
            self.latest_signal_report = None
            self.signal_report.clear()
            self.schematic_netlist = None
            self.netlist_source_label.setText("No schematic netlist imported")
            self.netlist_power_view.clear()
            self.netlist_diff_table.setRowCount(0)

            loaded_db = load_project_db(self.board, self.cfg)
            project_notes: list[str] = []
            if project is not None:
                project_notes = apply_kicad_project(self.board, project, self.cfg, self.db)

            sch_candidate = None
            if project is not None:
                sch_candidate = project.schematic_path or project.fallback_netlist_path
            elif pcb_path.with_suffix(".kicad_sch").is_file():
                sch_candidate = pcb_path.with_suffix(".kicad_sch")

            if sch_candidate is not None:
                try:
                    netlist = load_schematic_netlist(sch_candidate)
                    apply_schematic_netlist(self.board, netlist, self.cfg)
                    self.schematic_netlist = netlist
                    self.netlist_source_label.setText(
                        f"{Path(netlist.source).name} ({len(netlist.hierarchical_sheets)} sheets)"
                    )
                    self._populate_netlist_report()
                    project_notes.append(
                        f"Netlist: {Path(netlist.source).name} ({len(netlist.hierarchical_sheets)} sheets)"
                    )
                except (OSError, RuntimeError, ValueError) as net_exc:
                    if (
                        project is not None
                        and project.fallback_netlist_path
                        and sch_candidate != project.fallback_netlist_path
                    ):
                        try:
                            netlist = load_schematic_netlist(project.fallback_netlist_path)
                            apply_schematic_netlist(self.board, netlist, self.cfg)
                            self.schematic_netlist = netlist
                            self.netlist_source_label.setText(Path(netlist.source).name)
                            self._populate_netlist_report()
                            project_notes.append(f"Netlist: {Path(netlist.source).name}")
                        except (OSError, RuntimeError, ValueError):
                            self.netlist_source_label.setText(
                                f"Schematic found ({sch_candidate.name}), netlist export unavailable"
                            )
                    else:
                        self.netlist_source_label.setText(
                            f"Schematic found ({sch_candidate.name}): {net_exc}"
                        )

            self.profile_store = SimulationProfileStore(
                pcb_path.with_suffix(".kify-profiles.json")
            )
            try:
                self.profile_store.ensure_reference_snapshots(self.cfg)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                QMessageBox.warning(self, "Snapshot Profiles Unavailable", str(exc))
                self.profile_store = None

            self._populate_simulation_profiles()
            self._rebuild_layer_panel()
            self._populate_objects()
            self._populate_nets()
            self.board_2d.set_data(self.board, [], [])
            self.board_3d.set_board(self.board)
            self.run_all()
            self._preload_reference_snapshots()

            tags = []
            if project is not None:
                tags.append(f"Project: {project.project_name}.kicad_pro")
            if loaded_db:
                tags.append("Loaded KiFy.json")
            suffix = f" [{' | '.join(tags)}]" if tags else ""
            self.setWindowTitle(f"KiFy v0.3 — {self.board.title or pcb_path.name}{suffix}")
            if project_notes:
                self.status.showMessage(" | ".join(project_notes), 7000)
        except Exception as exc:
            QMessageBox.critical(self, "Parse Error", str(exc))

    def save_sidecar(self):
        if not self.board:
            return
        p = save_project_db(self.board, self.cfg, self.results)
        self.status.showMessage(f"Saved local project database: {p}", 5000)

    def _set_profile_controls_enabled(self, enabled: bool):
        self.profile_name.setEnabled(enabled)
        self.profile_list.setEnabled(enabled)
        self.profile_save_btn.setEnabled(enabled)
        self.profile_load_btn.setEnabled(enabled)
        self.profile_compare_btn.setEnabled(enabled)

    def _populate_simulation_profiles(self):
        self.profile_list.clear()
        if not self.profile_store:
            self._set_profile_controls_enabled(False)
            return
        try:
            self.profile_list.addItems(self.profile_store.names())
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "Profile Error", str(exc))
            self._set_profile_controls_enabled(False)
            return
        self._set_profile_controls_enabled(True)

    def _preload_reference_snapshots(self):
        if not self.board or not self.profile_store:
            return
        names = (
            "Room temperature — 25 °C",
            "Outdoor average — 10 °C reference",
        )
        scheduled = 0
        for name in names:
            profile_cfg = deepcopy(self.cfg)
            try:
                self.profile_store.apply(name, profile_cfg)
            except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
                QMessageBox.critical(self, "Snapshot Preload Failed", str(exc))
                return
            key = self.simulation_cache.key_for(self.board, profile_cfg)
            if self.simulation_cache.contains(key) or key in self.pending_simulations:
                continue
            self._start_simulation_task(key, profile_cfg)
            scheduled += 1
        message = (
            "Preloading room-temperature and outdoor-reference snapshots in the background…"
            if scheduled else "Reference snapshots are already cached."
        )
        self.status.showMessage(message, 5000)

    def _start_simulation_task(self, key: str, cfg: KifyConfig):
        if not self.board or key in self.pending_simulations:
            return
        task = _SimulationTask(key, deepcopy(self.board), deepcopy(self.db), deepcopy(cfg))
        task.signals.finished.connect(self._on_simulation_task_finished)
        self.pending_simulations.add(key)
        self.simulation_pool.start(task)

    def _on_simulation_task_finished(self, key: str, result: object, error: str):
        self.pending_simulations.discard(key)
        if error:
            if key == self.active_simulation_key:
                self.active_simulation_key = None
                if self.run_button:
                    self.run_button.setEnabled(True)
                self.sim_tab.set_running(False)
                QMessageBox.critical(self, "Simulation Failed", error)
            else:
                self.status.showMessage(f"Snapshot preload failed: {error.splitlines()[-1]}", 10000)
            return
        if not isinstance(result, SimulationSnapshot):
            if key == self.active_simulation_key:
                self.active_simulation_key = None
                if self.run_button:
                    self.run_button.setEnabled(True)
                self.sim_tab.set_running(False)
            QMessageBox.critical(self, "Simulation Failed", "Simulation worker returned an invalid result.")
            return
        self.simulation_cache.put(key, result)
        if key != self.active_simulation_key:
            return
        self.active_simulation_key = None
        if self.run_button:
            self.run_button.setEnabled(True)
        self.sim_tab.set_running(False)
        self._apply_simulation_snapshot(result)
        self.status.showMessage("Simulation complete. Results cached.", 5000)

    def _apply_simulation_snapshot(self, snapshot: SimulationSnapshot):
        self.board = snapshot.board
        self.results = snapshot.results
        self.stress_events = snapshot.stress_events
        self.board_2d.board = self.board
        self.board_3d.set_board(self.board)
        self._populate_components()
        self._populate_results()
        self.board_2d.results = self.results
        self.board_2d.stress_events = self.stress_events
        self.board_2d.refresh_overlays()
        self.board_3d.update()
        self.sim_tab.refresh(self.board)
        if self.schematic_netlist:
            self._populate_netlist_report()
        self.stress_table.setRowCount(len(self.stress_events))
        for row, event in enumerate(self.stress_events):
            values = [str(event.rank), event.ref, event.severity, event.reason]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self.stress_table.setItem(row, col, item)
        self.stress_table.resizeColumnsToContents()

        if self.board_2d.selected_ref:
            self._update_inspector(self.board.components.get(self.board_2d.selected_ref))

        n_p = sum(1 for r in self.results if r.severity == "PASS")
        n_w = sum(1 for r in self.results if r.severity == "WARN")
        n_f = sum(1 for r in self.results if r.severity == "FAIL")
        tm = self.board.thermal.max_temp_c if self.board.thermal else 0.0
        score = calculate_board_score(
            self.results, self.stress_events, tm, self.cfg.thermal_warn_c
        )
        self.lbl_summary.setText(
            f"PASS: {n_p} | WARN: {n_w} | FAIL: {n_f} | "
            f"Tmax: {tm:.1f}°C | Score: {score.value}/100 ({score.grade})"
        )
        bg = "#196c2e" if n_f == 0 and n_w == 0 else ("#9e6a03" if n_f == 0 else "#b62324")
        self.lbl_summary.setStyleSheet(
            f"background: {bg}; color: white; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        )

    def _save_simulation_profile(self):
        if not self.profile_store:
            return
        try:
            self.profile_store.save(self.profile_name.text(), self.cfg)
            self._populate_simulation_profiles()
            self.status.showMessage(f"Saved simulation profile: {self.profile_name.text().strip()}", 5000)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "Profile Error", str(exc))

    def _load_simulation_profile(self):
        if not self.profile_store or not self.profile_list.currentItem():
            return
        name = self.profile_list.currentItem().text()
        try:
            self.profile_store.apply(name, self.cfg)
            self.cfg.save(self.config_path)
            self.run_all()
            self.save_sidecar()
            self.status.showMessage(f"Loaded simulation profile: {name}", 5000)
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "Profile Error", str(exc))

    def _compare_simulation_profiles(self):
        if not self.profile_store or not self.board:
            return
        names = [item.text() for item in self.profile_list.selectedItems()]
        if len(names) < 2:
            QMessageBox.information(self, "Compare Profiles", "Select at least two profiles to compare.")
            return
        task = _ProfileComparisonTask(
            deepcopy(self.board),
            deepcopy(self.db),
            deepcopy(self.cfg),
            self.profile_store,
            names,
            self.simulation_cache,
        )
        task.signals.finished.connect(self._on_profile_comparison_finished)
        self.profile_compare_btn.setEnabled(False)
        self.status.showMessage("Comparing profiles in the background…")
        self.simulation_pool.start(task)

    def _on_profile_comparison_finished(self, _key: str, result: object, error: str):
        self.profile_compare_btn.setEnabled(True)
        if error:
            QMessageBox.critical(self, "Profile Comparison Error", error)
            return
        if not isinstance(result, list):
            QMessageBox.critical(self, "Profile Comparison Error", "Comparison worker returned an invalid result.")
            return
        comparisons = [item for item in result if isinstance(item, ProfileComparison)]
        if len(comparisons) != len(result):
            QMessageBox.critical(self, "Profile Comparison Error", "Comparison worker returned malformed data.")
            return
        self.profile_report.setPlainText("\n\n".join(
            f"{item.name}\n"
            f"  Operating point: {item.vin_v:.2f} V, {item.load_a:.2f} A, "
            f"{item.duration_min / 60.0:.2f} h\n"
            f"  Board peak: {item.max_temp_c:.1f} °C ({item.hotspot_component})\n"
            f"  Verification: {item.fail_count} FAIL, {item.warn_count} WARN\n"
            f"  First estimated stress event: {item.first_stress_event}"
            for item in comparisons
        ))
        self.status.showMessage("Profile comparison complete.", 5000)

    def run_all(self):
        if not self.board:
            return
        key = self.simulation_cache.key_for(self.board, self.cfg)
        self.active_simulation_key = key
        cached = self.simulation_cache.get(key)
        if cached:
            self.active_simulation_key = None
            if self.run_button:
                self.run_button.setEnabled(True)
            self.sim_tab.set_running(False)
            self._apply_simulation_snapshot(cached)
            self.status.showMessage("Loaded simulation from cache.", 4000)
            return
        if self.run_button:
            self.run_button.setEnabled(False)
        self.sim_tab.set_running(True)
        self.status.showMessage("Running simulation in the background…")
        self._start_simulation_task(key, self.cfg)

    def _populate_components(self):
        if not self.board:
            return
        q = self.comp_filter.text().strip().lower()
        comps = sorted(self.board.components.values(), key=lambda c: c.ref)
        if q:
            comps = [c for c in comps if q in c.ref.lower() or q in c.value.lower() or q in c.category.lower() or any(q in p.net.lower() for p in c.pins)]
        self.comp_table.setRowCount(len(comps))
        for row, c in enumerate(comps):
            tc = self.board.thermal.comp_temps.get(c.ref, self.cfg.ambient_temp_c) if self.board.thermal else 0.0
            pw = scaled_comp_power(c, self.cfg.sim_vin_v, self.cfg.sim_iload_a)
            lab_parts = []
            if c.measured_voltage_v is not None:
                lab_parts.append(f"{c.measured_voltage_v:.2f}V")
            if c.measured_temp_c is not None:
                lab_parts.append(f"{c.measured_temp_c:.1f}°C")
            lab_str = " / ".join(lab_parts) if lab_parts else "-"
            pins_str = ", ".join(f"{p.number}:{p.role}->{p.net}" for p in c.pins[:5])
            vals = [
                "✓" if c.visible else "✗",
                c.ref,
                c.value,
                c.category,
                "-" if c.voltage_rating_v is None else f"{c.voltage_rating_v:.0f}V",
                f"{pw:.2f}",
                f"{tc:.1f}",
                lab_str,
                c.layer,
                pins_str,
            ]
            for col, text in enumerate(vals):
                it = QTableWidgetItem(text); it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.comp_table.setItem(row, col, it)
        self.comp_table.resizeColumnsToContents()

    def _on_comp_table_clicked(self, row: int, _col: int):
        if not self.board:
            return
        item = self.comp_table.item(row, 1)
        if item and item.text() in self.board.components:
            ref = item.text()
            self.board_2d.selected_ref = ref
            self.board_3d.selected_ref = ref
            self._update_inspector(self.board.components[ref])

    def _locate_selected_component(self):
        if not self.board:
            return
        row = self.comp_table.currentRow()
        if row < 0:
            return
        item = self.comp_table.item(row, 1)
        if item and self.board_2d.focus_component(item.text()):
            self.board_3d.selected_ref = item.text()
            self.board_3d.update()
            self.tabs.setCurrentIndex(0)

    def _cross_probe_target(self, target_text: str):
        if not self.board or not target_text:
            return
        for tok in target_text.replace("(", " ").replace(")", " ").replace("/", " ").split():
            base = tok.split(".", 1)[0]
            if base in self.board.components:
                self.board_2d.focus_component(base)
                self.board_3d.selected_ref = base
                self.board_3d.update()
                self.tabs.setCurrentIndex(0)
                return
        for candidate in [part.strip() for part in target_text.split("/")]:
            if self.board_2d.focus_net(candidate):
                self.board_3d.highlighted_net = candidate
                self.board_3d.update()
                self.tabs.setCurrentIndex(0)
                return
        if self.board_2d.focus_net(target_text.strip()):
            self.board_3d.highlighted_net = target_text.strip()
            self.board_3d.update()
            self.tabs.setCurrentIndex(0)

    def _locate_selected_result(self):
        row = self.res_table.currentRow()
        if row >= 0:
            self._cross_probe_result_row(row)

    def _cross_probe_result_row(self, row: int):
        item = self.res_table.item(row, 2)
        if item:
            self._cross_probe_target(item.text())

    def _cross_probe_stress_row(self, row: int):
        item = self.stress_table.item(row, 1)
        if item:
            self._cross_probe_target(item.text())

    def _cross_probe_netlist_row(self, row: int):
        item = self.netlist_diff_table.item(row, 1)
        if item:
            self._cross_probe_target(item.text())

    def _open_comp_inspector(self, row: int, _col: int):
        if not self.board:
            return
        item = self.comp_table.item(row, 1)
        if not item:
            return
        ref = item.text()
        comp = self.board.components.get(ref)
        if comp:
            dlg = ComponentInspectorDialog(comp, self)
            if dlg.exec():
                dlg.apply()
                self.run_all()
                self.save_sidecar()

    def _populate_results(self):
        self.res_table.setRowCount(len(self.results))
        colors = {"PASS": QColor("#123d23"), "WARN": QColor("#4d3800"), "FAIL": QColor("#4c1518")}
        for row, r in enumerate(self.results):
            for col, text in enumerate([r.severity, r.rule_id, r.target, r.title, r.measured, f"{r.expected} — {r.details}"]):
                it = QTableWidgetItem(text); it.setBackground(colors.get(r.severity, QColor("#161b22")))
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.res_table.setItem(row, col, it)
        self.res_table.resizeColumnsToContents()

    def open_legend_settings(self):
        dlg = LegendSettingsDialog(self.cfg, self.board, self)
        if dlg.exec():
            dlg.apply()
            self.cfg.save(self.config_path)
            self.board_2d.refresh_overlays()
            self.board_3d.update()
            self.sim_tab.canvas.update()
            if self.board:
                self.save_sidecar()

    def open_settings(self):
        dlg = SettingsDialog(self.cfg, self.board, self)
        if dlg.exec():
            dlg.apply()
            self.cfg.save(self.config_path)
            self.setStyleSheet(get_stylesheet(self.cfg.theme))
            self.board_2d.refresh_overlays()
            self.board_3d.update()
            self.run_all()
            if self.board:
                self.save_sidecar()

    def export_md(self):
        if not self.board:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Report + Proofs", "KiFy_report.md", "Markdown (*.md)")
        if path:
            export_report_markdown(Path(path), self.board, self.cfg, self.results)
            self.status.showMessage(f"Exported Markdown report: {path}", 5000)

    def export_pdf(self):
        if not self.board:
            return
        if self.active_simulation_key:
            QMessageBox.information(
                self, "PDF Export", "Wait for the current board simulation to finish before exporting."
            )
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Board Summary PDF", "KiFy_board_report.pdf", "PDF (*.pdf)"
        )
        if not path:
            return
        pdf_path = Path(path)
        if pdf_path.suffix.lower() != ".pdf":
            pdf_path = pdf_path.with_suffix(".pdf")
        images = {
            "board-view": self.board_2d.grab().toImage(),
            "thermal-plot": self.sim_tab.canvas.grab().toImage(),
        }
        try:
            html, score = build_report_html(
                self.board, self.cfg, self.results, self.stress_events,
                images, self.latest_signal_report,
            )
            write_report_pdf(pdf_path, html, images)
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            QMessageBox.critical(self, "PDF Export Failed", str(exc))
            return
        self.status.showMessage(
            f"Exported board report PDF (score {score.value}/100): {pdf_path}", 7000
        )

    def export_csv(self):
        if not self.board:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", "KiFy_report.csv", "CSV (*.csv)")
        if path:
            export_report_csv(Path(path), self.results)
            self.status.showMessage(f"Exported CSV report: {path}", 5000)

    def _export_widget_png(self, widget: QWidget, default_name: str):
        path, _ = QFileDialog.getSaveFileName(self, "Export PNG", default_name, "PNG Image (*.png)")
        if path:
            widget.grab().save(path, "PNG")
            self.status.showMessage(f"Exported PNG: {path}", 5000)