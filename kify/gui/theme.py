from PySide6.QtGui import QColor


def thermal_color(temp_c: float, t_min: float, t_max: float) -> QColor:
    """FLIR Ironbow-inspired thermal colormap (deep blue -> purple -> red -> orange -> yellow -> white)."""
    span = max(1.0, t_max - t_min)
    t = max(0.0, min(1.0, (temp_c - t_min) / span))
    stops = [
        (0.00, (18, 24, 90)),
        (0.25, (92, 22, 138)),
        (0.50, (196, 38, 66)),
        (0.75, (242, 140, 24)),
        (0.92, (252, 232, 72)),
        (1.00, (255, 255, 240)),
    ]
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t0 <= t <= t1:
            f = (t - t0) / max(1e-6, t1 - t0)
            return QColor(
                int(c0[0] + f * (c1[0] - c0[0])),
                int(c0[1] + f * (c1[1] - c0[1])),
                int(c0[2] + f * (c1[2] - c0[2])),
            )
    return QColor(255, 255, 240)


def impedance_color(
    z0: float,
    target: float = 50.0,
    tol_pct: float = 15.0,
    z_min: float | None = None,
    z_max: float | None = None,
) -> QColor:
    """Maps Z0 either across an explicit [z_min, z_max] range or around target ± tol_pct."""
    if z_min is not None and z_max is not None:
        span = max(1.0, z_max - z_min)
        t = max(0.0, min(1.0, (z0 - z_min) / span))
        if t < 0.20:
            return QColor("#2f81f7")
        if t < 0.40:
            return QColor("#39c5cf")
        if t <= 0.65:
            return QColor("#3fb950")
        if t <= 0.85:
            return QColor("#d29922")
        return QColor("#f85149")

    tol = max(0.01, tol_pct / 100.0)
    diff = (z0 - target) / max(10.0, target)
    if abs(diff) <= tol:
        return QColor("#3fb950")
    if diff < -tol:
        return QColor("#39c5cf") if diff > -2.5 * tol else QColor("#2f81f7")
    return QColor("#d29922") if diff < 2.8 * tol else QColor("#f85149")


def get_stylesheet(theme_name: str) -> str:
    if theme_name == "KiCad Classic":
        return """
        QMainWindow, QDialog { background: #262930; color: #e2e8f0; }
        QMenuBar { background: #1e2127; color: #e2e8f0; border-bottom: 1px solid #353b45; }
        QMenuBar::item:selected { background: #2f5e9e; }
        QToolBar { background: #1e2127; border-bottom: 1px solid #353b45; spacing: 6px; padding: 4px; }
        QDockWidget::title { background: #1b1e24; color: #8ab4f8; padding: 6px; font-weight: bold; }
        QTabWidget::pane { border: 1px solid #353b45; background: #181a1f; }
        QTabBar::tab { background: #22262e; color: #cbd5e1; padding: 7px 14px; border: 1px solid #353b45; margin-right: 2px; }
        QTabBar::tab:selected { background: #2f5e9e; color: #ffffff; font-weight: bold; }
        QPushButton { background: #2c323d; color: #f1f5f9; border: 1px solid #475569; padding: 5px 12px; border-radius: 4px; }
        QPushButton:hover { background: #3b4454; border-color: #60a5fa; }
        QTableWidget { background: #181b20; alternate-background-color: #1e2229; color: #e2e8f0; gridline-color: #2d333d; }
        QHeaderView::section { background: #232830; color: #e2e8f0; padding: 5px; border: 1px solid #353b45; font-weight: bold; }
        QComboBox, QDoubleSpinBox, QSpinBox, QLineEdit { background: #181b20; color: #f1f5f9; border: 1px solid #475569; padding: 3px 6px; border-radius: 3px; }
        QStatusBar { background: #1a1d22; color: #94a3b8; border-top: 1px solid #353b45; }
        """
    if theme_name == "High Contrast":
        return """
        QMainWindow, QDialog { background: #0b0d10; color: #ffffff; }
        QToolBar, QMenuBar { background: #000000; color: #ffffff; border-bottom: 1px solid #525866; }
        QDockWidget::title { background: #111419; color: #ffd60a; padding: 6px; font-weight: bold; }
        QTabWidget::pane { border: 1px solid #525866; background: #000000; }
        QTabBar::tab { background: #111419; color: #e2e8f0; padding: 7px 14px; border: 1px solid #525866; }
        QTabBar::tab:selected { background: #ffd60a; color: #000000; font-weight: bold; }
        QPushButton { background: #1c2128; color: #ffffff; border: 1px solid #768390; padding: 5px 12px; border-radius: 3px; }
        QPushButton:hover { border-color: #ffd60a; }
        QTableWidget { background: #000000; color: #ffffff; gridline-color: #30363d; }
        QHeaderView::section { background: #161b22; color: #ffd60a; padding: 5px; border: 1px solid #525866; }
        QComboBox, QDoubleSpinBox, QSpinBox, QLineEdit { background: #000000; color: #ffffff; border: 1px solid #768390; padding: 3px 6px; }
        """
    # Default: KiCad Dark (Modern PCBnew 8/9/10 inspired)
    return """
    QMainWindow, QDialog { background: #16191f; color: #e6edf3; font-family: "Inter", "Segoe UI", "Sans"; }
    QMenuBar { background: #111419; color: #c9d1d9; border-bottom: 1px solid #262c36; }
    QMenuBar::item:selected { background: #1f6feb; color: #ffffff; }
    QToolBar { background: #111419; border-bottom: 1px solid #262c36; spacing: 6px; padding: 5px 8px; }
    QDockWidget { color: #e6edf3; }
    QDockWidget::title { background: #111419; color: #79c0ff; padding: 6px 8px; border-bottom: 1px solid #262c36; font-weight: bold; }
    QTabWidget::pane { border: 1px solid #262c36; background: #0f1216; }
    QTabBar::tab { background: #161b22; color: #8b949e; padding: 8px 16px; border: 1px solid #262c36; border-bottom: none; margin-right: 2px; border-top-left-radius: 4px; border-top-right-radius: 4px; }
    QTabBar::tab:selected { background: #1f6feb; color: #ffffff; font-weight: bold; }
    QTabBar::tab:hover:!selected { background: #21262d; color: #e6edf3; }
    QPushButton { background: #21262d; color: #e6edf3; border: 1px solid #30363d; padding: 6px 12px; border-radius: 5px; font-weight: 500; }
    QPushButton:hover { background: #30363d; border-color: #58a6ff; }
    QPushButton#primary { background: #1f6feb; border-color: #388bfd; color: #ffffff; font-weight: bold; }
    QPushButton#primary:hover { background: #388bfd; }
    QTableWidget { background: #0f1216; alternate-background-color: #161b22; color: #e6edf3; gridline-color: #21262d; selection-background-color: #1f6feb; border: none; }
    QHeaderView::section { background: #161b22; color: #c9d1d9; padding: 6px; border: 1px solid #262c36; font-weight: bold; }
    QComboBox, QDoubleSpinBox, QSpinBox, QLineEdit { background: #0d1117; color: #e6edf3; border: 1px solid #30363d; padding: 4px 8px; border-radius: 4px; }
    QComboBox:focus, QDoubleSpinBox:focus, QLineEdit:focus { border-color: #58a6ff; }
    QListWidget { background: #0f1216; color: #c9d1d9; border: 1px solid #262c36; }
    QListWidget::item:selected { background: #1f6feb; color: #ffffff; }
    QSlider::groove:horizontal { height: 6px; background: #21262d; border-radius: 3px; }
    QSlider::handle:horizontal { width: 14px; margin: -4px 0; background: #58a6ff; border-radius: 7px; }
    QStatusBar { background: #111419; color: #8b949e; border-top: 1px solid #262c36; }
    QCheckBox { spacing: 6px; }
    """