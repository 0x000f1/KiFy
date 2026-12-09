import math
import re
from typing import Dict, List, Optional, Set

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QWidget

from ..config import KifyConfig
from ..models import BoardModel, CheckResult, Component
from ..physics import scaled_comp_power
from ..signal_sim import StressEvent, classify_net, simulated_net_current_a
from .theme import impedance_color, thermal_color


class Board2DWidget(QWidget):
    cursorMoved = Signal(float, float, str)
    componentInspected = Signal(object)
    legendConfigureRequested = Signal()

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: Optional[BoardModel] = None
        self.results: List[CheckResult] = []
        self.stress_events: List[StressEvent] = []
        self.packet_nets: Set[str] = set()
        self.visible_layers: Set[str] = {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}
        self.active_layer: str = "F.Cu"
        self.view_mode: str = "Standard KiCad"
        self.highlighted_net: Optional[str] = None
        self.selected_ref: Optional[str] = None
        self.flip_bottom: bool = False

        self.zoom: float = 12.0
        self.pan_x: float = 0.0
        self.pan_y: float = 0.0
        self._panning = False
        self._last_pos = QPointF()
        self._hover_pos = QPointF()
        self._hover_comp: Optional[Component] = None
        self._status_by_ref: Dict[str, str] = {}
        self._stress_by_ref: Dict[str, StressEvent] = {}
        self._thermal_pixmap: Optional[QPixmap] = None
        self._zone_cache: List[tuple[str, str, QPolygonF, QRectF]] = []
        self._legend_rect = QRectF()
        self._anim_phase: float = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick_anim)
        self._timer.start(45)
        self.setMouseTracking(True)

    def set_data(self, board: BoardModel, results: List[CheckResult], stress_events: List[StressEvent]):
        self.board, self.results, self.stress_events = board, results, stress_events
        self._zone_cache.clear()
        for z in board.zones:
            poly = QPolygonF([QPointF(x, y) for x, y in z.points])
            self._zone_cache.append((z.layer, z.net, poly, poly.boundingRect()))
        self.refresh_overlays()
        self.fit_board()

    def refresh_overlays(self):
        self._status_by_ref.clear()
        self._stress_by_ref.clear()
        for ev in self.stress_events:
            if ev.ref not in self._stress_by_ref or ev.rank < self._stress_by_ref[ev.ref].rank:
                self._stress_by_ref[ev.ref] = ev
        if self.board:
            rank = {"PASS": 1, "WARN": 2, "FAIL": 3}
            for r in self.results:
                for tok in r.target.replace("(", " ").replace(")", " ").replace("/", " ").split():
                    if tok in self.board.components:
                        prev = self._status_by_ref.get(tok, "PASS")
                        if rank.get(r.severity, 0) >= rank.get(prev, 0):
                            self._status_by_ref[tok] = r.severity
        self._thermal_pixmap = None
        if self.board and self.board.thermal:
            grid = self.board.thermal.grid
            ny, nx = len(grid), (len(grid[0]) if grid else 0)
            if nx and ny:
                img = QImage(nx, ny, QImage.Format_RGBA8888)
                t_min, t_max = self.cfg.resolve_thermal_legend_range(self.board)
                alpha = int(self.cfg.heatmap_opacity * 255)
                for y in range(ny):
                    for x in range(nx):
                        c = thermal_color(grid[y][x], t_min, t_max)
                        c.setAlpha(alpha)
                        img.setPixelColor(x, y, c)
                self._thermal_pixmap = QPixmap.fromImage(img)
        self.update()

    def fit_board(self):
        if not self.board:
            return
        out = self.board.outline
        zx = self.width() / max(10.0, out.width * 1.25)
        zy = self.height() / max(10.0, out.height * 1.25)
        self.zoom = max(2.0, min(zx, zy))
        self.pan_x = self.width() / 2.0 - (out.min_x + out.width / 2.0) * self.zoom
        self.pan_y = self.height() / 2.0 - (out.min_y + out.height / 2.0) * self.zoom
        self.update()

    def _center_world_box(self, min_x: float, min_y: float, max_x: float, max_y: float) -> None:
        if not self.board:
            return
        w_box = max(3.0, max_x - min_x)
        h_box = max(3.0, max_y - min_y)
        zx = self.width() / (w_box * 3.2)
        zy = self.height() / (h_box * 3.2)
        self.zoom = max(6.0, min(55.0, min(zx, zy)))
        wx = 0.5 * (min_x + max_x)
        wy = 0.5 * (min_y + max_y)
        if self.flip_bottom:
            cx = self.board.outline.min_x + self.board.outline.width / 2.0
            wx = 2.0 * cx - wx
        self.pan_x = self.width() / 2.0 - wx * self.zoom
        self.pan_y = self.height() / 2.0 - wy * self.zoom
        self.update()

    def focus_on_target(self, target: str) -> bool:
        """Cross-probes and zooms onto a component reference, net name, or keepout target."""
        if not self.board or not target:
            return False

        # 1. Try matching a component reference (e.g. 'U2', 'D1 / U1', 'U2 (C5)', 'R7.2')
        tokens = re.split(r"[\s()/.,\[\]]+", target.strip())
        for tok in tokens:
            if tok in self.board.components:
                comp = self.board.components[tok]
                self.selected_ref = comp.ref
                self.visible_layers.add(comp.layer)
                self.active_layer = comp.layer
                self.componentInspected.emit(comp)
                self._center_world_box(comp.min_x, comp.min_y, comp.max_x, comp.max_y)
                return True

        # 2. Try matching a routed net name
        all_nets = {tr.net for tr in self.board.tracks if tr.net} | {z.net for z in self.board.zones if z.net}
        matched_net = None
        if target in all_nets:
            matched_net = target
        else:
            for part in re.split(r"\s+/\s+|\s+", target.strip()):
                clean = part.strip("()")
                if clean in all_nets:
                    matched_net = clean
                    break
        if matched_net:
            self.highlighted_net = matched_net
            xs, ys = [], []
            for tr in self.board.tracks:
                if tr.net == matched_net:
                    xs.extend([tr.start[0], tr.end[0]])
                    ys.extend([tr.start[1], tr.end[1]])
            if xs and ys:
                self._center_world_box(min(xs), min(ys), max(xs), max(ys))
            else:
                self.update()
            return True

        # 3. Try matching Keepout #N
        m_ko = re.search(r"Keepout\s*#(\d+)", target, re.IGNORECASE)
        if m_ko:
            idx = int(m_ko.group(1)) - 1
            if 0 <= idx < len(self.board.keepouts):
                ko = self.board.keepouts[idx]
                xs = [pt[0] for pt in ko.points]
                ys = [pt[1] for pt in ko.points]
                self._center_world_box(min(xs), min(ys), max(xs), max(ys))
                return True

        return False

    def _w2s(self, x: float, y: float) -> QPointF:
        if self.flip_bottom and self.board:
            cx = self.board.outline.min_x + self.board.outline.width / 2.0
            x = 2.0 * cx - x
        return QPointF(x * self.zoom + self.pan_x, y * self.zoom + self.pan_y)

    def _s2w(self, pt: QPointF) -> tuple[float, float]:
        wx = (pt.x() - self.pan_x) / self.zoom
        wy = (pt.y() - self.pan_y) / self.zoom
        if self.flip_bottom and self.board:
            cx = self.board.outline.min_x + self.board.outline.width / 2.0
            wx = 2.0 * cx - wx
        return wx, wy

    def _tick_anim(self):
        if self.board and (self.view_mode == "Animated Current Flow" or self.packet_nets or self._stress_by_ref):
            self._anim_phase = (self._anim_phase + 0.045 * self.cfg.anim_speed) % 1.0
            self.update()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        pos = event.position()
        wx = (pos.x() - self.pan_x) / self.zoom
        wy = (pos.y() - self.pan_y) / self.zoom
        self.zoom = max(1.5, min(140.0, self.zoom * factor))
        self.pan_x = pos.x() - wx * self.zoom
        self.pan_y = pos.y() - wy * self.zoom
        self.update()

    def mousePressEvent(self, event):
        if event.button() in (Qt.MiddleButton, Qt.RightButton):
            self._panning = True
            self._last_pos = event.position()
            self.setCursor(Qt.ClosedHandCursor)
        elif event.button() == Qt.LeftButton:
            if self._legend_rect.contains(event.position()):
                self.legendConfigureRequested.emit()
                return
            wx, wy = self._s2w(event.position())
            hit = self._hit_component(wx, wy)
            if hit:
                self.selected_ref = hit.ref
                self.componentInspected.emit(hit)
                self.update()
            else:
                self._panning = True
                self._last_pos = event.position()
                self.setCursor(Qt.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        self._panning = False
        self.setCursor(Qt.ArrowCursor)

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._hover_pos = pos
        if self._panning:
            d = pos - self._last_pos
            self.pan_x += d.x()
            self.pan_y += d.y()
            self._last_pos = pos
            self.update()
            return
        if self._legend_rect.contains(pos):
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        if not self.board:
            return
        wx, wy = self._s2w(pos)
        hit = self._hit_component(wx, wy)
        changed = hit is not self._hover_comp
        self._hover_comp = hit
        if hit:
            self.componentInspected.emit(hit)
        if changed or hit:
            self.update()
        self.cursorMoved.emit(wx, wy, self._probe_at(wx, wy, hit))

    def _hit_component(self, wx: float, wy: float) -> Optional[Component]:
        if not self.board:
            return None
        candidates = [
            c for c in self.board.components.values()
            if c.visible and c.layer in self.visible_layers
            and (c.min_x - 0.3 <= wx <= c.max_x + 0.3 and c.min_y - 0.3 <= wy <= c.max_y + 0.3)
        ]
        if not candidates:
            return None
        for c in candidates:
            if c.layer == self.active_layer:
                return c
        return candidates[0]

    def _probe_at(self, wx: float, wy: float, hit: Optional[Component]) -> str:
        if not self.board:
            return ""
        if hit:
            t_s = f" | T={self.board.thermal.comp_temps[hit.ref]:.1f}°C" if (self.board.thermal and hit.ref in self.board.thermal.comp_temps) else ""
            power_nets = {
                pin.net for pin in hit.pins
                if pin.net and classify_net(pin.net, self.board, self.cfg) == "POWER_FLAG"
            }
            net_i = max(
                ((net, simulated_net_current_a(net, self.board, self.cfg)) for net in power_nets),
                key=lambda item: item[1],
                default=("signal", 0.02),
            )
            i_s = f" | power-net I≈{net_i[1]:.2f}A ({net_i[0]})"
            return f"{hit.ref} ({hit.value}) [{hit.layer}] P={scaled_comp_power(hit, self.cfg.sim_vin_v, self.cfg.sim_iload_a):.2f}W{i_s}{t_s}"
        best_tr, best_d = None, 0.8
        for tr in self.board.tracks:
            if tr.layer not in self.visible_layers:
                continue
            d = self._pt_seg_dist(wx, wy, tr.start[0], tr.start[1], tr.end[0], tr.end[1])
            if d < best_d:
                best_d, best_tr = d, tr
        if best_tr:
            ncls = classify_net(best_tr.net, self.board, self.cfg)
            return (
                f"Track [{best_tr.layer}] {best_tr.net} ({ncls}) | "
                f"w={best_tr.width_mm:.2f}mm | Z0={best_tr.impedance_ohm:.2f}Ω | "
                f"J={best_tr.current_density_a_mm2:.2f}A/mm² | "
                f"Imax={best_tr.max_current_a:.2f}A | Isim={best_tr.sim_current_a:.2f}A | "
                f"ΔT={best_tr.temp_rise_c:.2f}°C"
            )
        if self.board.thermal:
            out = self.board.outline
            if out.min_x <= wx <= out.max_x and out.min_y <= wy <= out.max_y:
                g = self.board.thermal.grid
                gx = max(0, min(len(g[0]) - 1, int((wx - out.min_x) / out.width * len(g[0]))))
                gy = max(0, min(len(g) - 1, int((wy - out.min_y) / out.height * len(g))))
                return f"PCB Thermal: {g[gy][gx]:.1f} °C"
        return ""

    @staticmethod
    def _pt_seg_dist(px, py, x1, y1, x2, y2) -> float:
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        if l2 < 1e-9:
            return math.hypot(px - x1, py - y1)
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
        return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))

    def _power_flow_color(self, net: str) -> QColor:
        u = net.upper()
        if any(k in u for k in ("V_IN", "V_PROT", "F1", "Q1", "D3", "D5")):
            return QColor("#ff595e")
        if "+5V" in u or "BUCK" in u:
            return QColor("#ffca3a")
        if "+3.3V" in u:
            return QColor("#00bbf9")
        net_class = classify_net(net, self.board, self.cfg) if self.board else "SIGNAL"
        if net_class == "POWER_FLAG":
            return QColor("#ff595e")
        if net_class == "GND":
            return QColor("#8ac926")
        return QColor("#94a3b8")

    def _is_animated_flow_net(self, net: str) -> bool:
        if not self.board or not net:
            return False
        return simulated_net_current_a(net, self.board, self.cfg) >= self.cfg.legend_flow_min_a

    def _legend_entries(self) -> tuple[str, List[tuple[QColor, str]]]:
        mode = self.view_mode
        if mode == "Impedance (Z₀ Ω)":
            target = self.cfg.target_impedance_ohm
            values = [track.impedance_ohm for track in self.board.tracks] if self.board else []
            bounds = f"{min(values):.1f}–{max(values):.1f} Ω" if values else "no track data"
            if self.cfg.legend_impedance_mode == "target":
                tol = self.cfg.legend_impedance_tol_pct / 100.0
                return f"Z₀ ({self.cfg.legend_impedance_mode}) · {bounds}", [
                    (impedance_color(target * (1.0 - 2.6 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"Low (< {target * (1.0 - 2.5 * tol):.1f} Ω)"),
                    (impedance_color(target * (1.0 - 1.5 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"Below ({target * (1.0 - 2.5 * tol):.1f}–{target * (1.0 - tol):.1f} Ω)"),
                    (impedance_color(target, target, self.cfg.legend_impedance_tol_pct),
                     f"Target ({target:.1f} Ω ±{self.cfg.legend_impedance_tol_pct:.0f}%)"),
                    (impedance_color(target * (1.0 + 1.5 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"Above ({target * (1.0 + tol):.1f}–{target * (1.0 + 2.8 * tol):.1f} Ω)"),
                    (impedance_color(target * (1.0 + 3.0 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"High (> {target * (1.0 + 2.8 * tol):.1f} Ω)"),
                ]
            z_lo, z_hi = self.cfg.resolve_impedance_legend_range(self.board)
            step = (z_hi - z_lo) / 4.0
            return f"Z₀ ({self.cfg.legend_impedance_mode}) · {bounds}", [
                (impedance_color(z_lo + i * step, target, z_min=z_lo, z_max=z_hi), f"{z_lo + i * step:.1f} Ω")
                for i in range(5)
            ]
        if mode == "Current Density":
            j_lo, j_hi = self.cfg.resolve_current_legend_range(self.board)
            step = (j_hi - j_lo) / 3.0
            return f"Current J ({self.cfg.legend_current_mode}, A/mm²)", [
                (thermal_color(j_lo + i * step, j_lo, j_hi), f"{j_lo + i * step:.2f}")
                for i in range(4)
            ]
        if mode == "Thermal Heatmap":
            low, high = self.cfg.resolve_thermal_legend_range(self.board)
            q1 = low + 0.33 * (high - low)
            q2 = low + 0.67 * (high - low)
            return f"Temp ({self.cfg.legend_thermal_mode}, °C)", [
                (thermal_color(low, low, high), f"{low:.1f} °C (min)"),
                (thermal_color(q1, low, high), f"{q1:.1f} °C"),
                (thermal_color(q2, low, high), f"{q2:.1f} °C"),
                (thermal_color(high, low, high), f"{high:.1f} °C (peak)"),
            ]
        if mode == "Verification Status":
            return "Verification status", [
                (QColor("#2ea043"), "PASS"),
                (QColor("#d29922"), "WARN"),
                (QColor("#f85149"), "FAIL"),
                (QColor("#8b949e"), "No result"),
            ]
        if mode == "Animated Current Flow":
            return f"Flow (>= {self.cfg.legend_flow_min_a:.2f} A)", [
                (self._power_flow_color("+V_IN_MAIN"), "+VIN / protected"),
                (self._power_flow_color("+5V"), "+5 V"),
                (self._power_flow_color("+3.3V"), "+3.3 V"),
                (self._power_flow_color("GND"), "GND"),
            ]
        if not self.board:
            return "Visible copper layers", []
        return "Visible copper layers", [
            (QColor(self.cfg.layer_colors.get(layer, "#94a3b8")), layer)
            for layer in self.board.copper_layers
            if layer in self.visible_layers
        ]

    def _draw_legend(self, painter: QPainter):
        title, entries = self._legend_entries()
        width = 270
        height = 30 + 19 * len(entries)
        x = max(8, self.width() - width - 10)
        y = 10
        self._legend_rect = QRectF(x, y, width, height)
        painter.save()
        painter.setBrush(QBrush(QColor(13, 17, 23, 235)))
        painter.setPen(QPen(QColor("#30363d"), 1))
        painter.drawRoundedRect(self._legend_rect, 5, 5)
        painter.setPen(QColor("#e6edf3"))
        painter.setFont(QFont("Sans", 8, QFont.Weight.Bold))
        painter.drawText(
            QRectF(x + 9, y + 5, width - 58, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title,
        )
        painter.setPen(QColor("#58a6ff"))
        painter.setFont(QFont("Monospace", 7, QFont.Weight.Bold))
        painter.drawText(
            QRectF(x + width - 52, y + 5, 44, 18),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "[Scale]",
        )
        painter.setFont(QFont("Monospace", 8))
        for index, (color, label) in enumerate(entries):
            row_y = y + 28 + index * 19
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(x + 10, row_y + 2, 18, 12), 2, 2)
            painter.setPen(QColor("#c9d1d9"))
            painter.drawText(
                QRectF(x + 36, row_y, width - 44, 17),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        painter.restore()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0d1015"))
        if not self.board:
            p.setPen(QColor("#6e7681"))
            p.setFont(QFont("Sans", 13))
            p.drawText(self.rect(), Qt.AlignCenter, "Open a .kicad_pro or .kicad_pcb file to begin")
            return

        out = self.board.outline
        # 1. CAD Grid
        if self.cfg.show_grid and self.zoom >= 3.5:
            step = max(0.5, self.cfg.grid_mm)
            while step * self.zoom < 10.0:
                step *= 2.0
            x0, y0 = self._s2w(QPointF(0, 0))
            x1, y1 = self._s2w(QPointF(self.width(), self.height()))
            gx, gx_max = math.floor(min(x0, x1) / step) * step, max(x0, x1)
            gy, gy_max = math.floor(min(y0, y1) / step) * step, max(y0, y1)
            p.setPen(QPen(QColor("#1a2029"), 1.0))
            while gx <= gx_max:
                sx = self._w2s(gx, 0).x()
                p.drawLine(QPointF(sx, 0), QPointF(sx, self.height()))
                gx += step
            while gy <= gy_max:
                sy = self._w2s(0, gy).y()
                p.drawLine(QPointF(0, sy), QPointF(self.width(), sy))
                gy += step

        # 2. Substrate + Solder Mask + Edge.Cuts
        board_rect = QRectF(self._w2s(out.min_x, out.min_y), self._w2s(out.max_x, out.max_y)).normalized()
        r_px = out.corner_radius * self.zoom
        p.setBrush(QBrush(QColor(self.cfg.solder_mask_color)))
        p.setPen(QPen(QColor(self.cfg.layer_colors.get("Edge.Cuts", "#e6d84c")), 2.0))
        p.drawRoundedRect(board_rect, r_px, r_px)

        draw_order = list(reversed(self.board.copper_layers)) if not self.flip_bottom else list(self.board.copper_layers)
        if self.active_layer in draw_order:
            draw_order.remove(self.active_layer)
            draw_order.append(self.active_layer)

        # 3. Exact Distortion-Free Filled Copper Zones
        if self.cfg.show_zones and self._zone_cache:
            z_alpha = int(self.cfg.zone_opacity * 255)
            p.save()
            cx = out.min_x + out.width / 2.0
            if self.flip_bottom:
                p.translate(self.pan_x + 2.0 * cx * self.zoom, self.pan_y)
                p.scale(-self.zoom, self.zoom)
            else:
                p.translate(self.pan_x, self.pan_y)
                p.scale(self.zoom, self.zoom)

            for layer in draw_order:
                if layer not in self.visible_layers:
                    continue
                base_c = QColor(self.cfg.layer_colors.get(layer, "#64748b"))
                for zlay, znet, poly, brect in self._zone_cache:
                    if zlay != layer:
                        continue
                    hi = (self.highlighted_net and znet == self.highlighted_net) or (znet in self.packet_nets)
                    is_pwr_flow = (self.view_mode == "Animated Current Flow" and self._is_animated_flow_net(znet))
                    if hi:
                        zc = QColor("#ffef5a"); zc.setAlpha(min(210, z_alpha + 85))
                    elif is_pwr_flow:
                        zc = self._power_flow_color(znet); zc.setAlpha(min(170, z_alpha + 40))
                    else:
                        zc = QColor(base_c); zc.setAlpha(20 if self.highlighted_net else z_alpha)
                    p.setBrush(QBrush(zc))
                    p.setPen(Qt.NoPen)
                    p.drawPolygon(poly, Qt.OddEvenFill)

                    if is_pwr_flow and brect.width() > 3.0 and brect.height() > 3.0:
                        p.save()
                        streak_clip = QPainterPath()
                        streak_clip.addPolygon(poly)
                        p.setClipPath(streak_clip, Qt.IntersectClip)
                        streak_color = self._power_flow_color(znet).lighter(155)
                        streak_color.setAlpha(185)
                        streak_pen = QPen(streak_color, 0.14)
                        p.setPen(streak_pen)
                        step = 5.5
                        x_start = brect.left() - brect.height() + self._anim_phase * step
                        while x_start < brect.right():
                            p.drawLine(
                                QPointF(x_start, brect.top()),
                                QPointF(x_start + brect.height(), brect.bottom()),
                            )
                            x_start += step
                        p.restore()
            p.restore()

        # 3b. Keepout / Antenna Areas
        for ko in self.board.keepouts:
            if ko.layer not in self.visible_layers or len(ko.points) < 3:
                continue
            ko_poly = QPolygonF([self._w2s(x, y) for x, y in ko.points])
            p.setBrush(QBrush(QColor(248, 81, 73, 45), Qt.BDiagPattern))
            p.setPen(QPen(QColor("#f85149"), 1.5, Qt.DashLine))
            p.drawPolygon(ko_poly, Qt.OddEvenFill)
            if self.zoom >= 6.0:
                p.setPen(QColor("#ff7b72"))
                p.setFont(QFont("Monospace", 7, QFont.Weight.Bold))
                p.drawText(ko_poly.boundingRect(), Qt.AlignCenter, "KEEPOUT")

        # 4. Multi-Layer Tracks + Current Flow + Packet Animation
        alpha_tr = int(self.cfg.track_opacity * 255)
        t_lo, t_hi = self.cfg.resolve_thermal_legend_range(self.board)
        j_lo, j_hi = self.cfg.resolve_current_legend_range(self.board)
        z_lo, z_hi = self.cfg.resolve_impedance_legend_range(self.board)
        for layer in draw_order:
            if layer not in self.visible_layers:
                continue
            for tr in self.board.tracks:
                if tr.layer != layer:
                    continue
                in_pkt = tr.net in self.packet_nets
                if in_pkt:
                    c = QColor("#00f5d4")
                elif self.view_mode == "Impedance (Z₀ Ω)":
                    if self.cfg.legend_impedance_mode == "target":
                        c = impedance_color(
                            tr.impedance_ohm,
                            self.cfg.target_impedance_ohm,
                            self.cfg.legend_impedance_tol_pct,
                        )
                    else:
                        c = impedance_color(
                            tr.impedance_ohm,
                            self.cfg.target_impedance_ohm,
                            z_min=z_lo,
                            z_max=z_hi,
                        )
                elif self.view_mode == "Current Density":
                    c = thermal_color(tr.current_density_a_mm2, j_lo, j_hi)
                elif self.view_mode == "Thermal Heatmap":
                    c = thermal_color(self.cfg.ambient_temp_c + tr.temp_rise_c, t_lo, t_hi)
                else:
                    c = QColor(self.cfg.layer_colors.get(layer, "#94a3b8"))

                if self.highlighted_net and not in_pkt:
                    c = QColor("#ffef5a") if tr.net == self.highlighted_net else QColor(c.red(), c.green(), c.blue(), 35)
                else:
                    c.setAlpha(255 if in_pkt else alpha_tr)

                pen = QPen(c, max(1.6 if in_pkt else 1.2, tr.width_mm * self.zoom))
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                p1, p2 = self._w2s(*tr.start), self._w2s(*tr.end)
                p.drawLine(p1, p2)

                if self.view_mode == "Animated Current Flow" and tr.sim_current_a >= self.cfg.legend_flow_min_a:
                    f = self._anim_phase
                    trail_start = max(0.0, f - 0.18)
                    flow_pen = QPen(self._power_flow_color(tr.net).lighter(155), max(2.0, tr.width_mm * self.zoom * 1.6))
                    flow_pen.setCapStyle(Qt.RoundCap)
                    p.setPen(flow_pen)
                    p.drawLine(
                        QPointF(p1.x() + (p2.x() - p1.x()) * trail_start,
                                p1.y() + (p2.y() - p1.y()) * trail_start),
                        QPointF(p1.x() + (p2.x() - p1.x()) * f,
                                p1.y() + (p2.y() - p1.y()) * f),
                    )

                if in_pkt:
                    f = self._anim_phase
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(QColor("#ffffff")))
                    p.drawEllipse(QPointF(p1.x() + (p2.x() - p1.x()) * f, p1.y() + (p2.y() - p1.y()) * f), 4.2, 4.2)

        # 5. Vias
        if self.cfg.show_vias:
            for v in self.board.vias:
                pt = self._w2s(v.x, v.y)
                r_out, r_in = max(1.8, (v.size_mm / 2.0) * self.zoom), max(0.8, (v.drill_mm / 2.0) * self.zoom)
                if v.net in self.packet_nets:
                    vc = QColor("#00f5d4")
                elif self.highlighted_net and v.net == self.highlighted_net:
                    vc = QColor("#ffef5a")
                elif self.view_mode == "Animated Current Flow":
                    vc = self._power_flow_color(v.net) if self._is_animated_flow_net(v.net) else QColor("#38414d")
                else:
                    vc = QColor(self.cfg.layer_colors.get("Via", "#c8d1dc"))
                p.setPen(Qt.NoPen); p.setBrush(QBrush(vc)); p.drawEllipse(pt, r_out, r_out)
                p.setBrush(QBrush(QColor("#0d1015"))); p.drawEllipse(pt, r_in, r_in)

        # 6. Components, Pads & Chronological POP #N Stress Badges
        status_colors = {"PASS": QColor("#2ea043"), "WARN": QColor("#d29922"), "FAIL": QColor("#f85149"), "NONE": QColor("#8b949e")}
        for comp in self.board.components.values():
            if not comp.visible or comp.layer not in self.visible_layers:
                continue
            rect = QRectF(self._w2s(comp.min_x, comp.min_y), self._w2s(comp.max_x, comp.max_y)).normalized()

            if self.view_mode == "Verification Status":
                sc = status_colors[self._status_by_ref.get(comp.ref, "NONE")]
                p.setPen(QPen(sc, 2.0)); p.setBrush(QBrush(QColor(sc.red(), sc.green(), sc.blue(), 80))); p.drawRect(rect)
            elif self.cfg.show_silkscreen or self.cfg.show_3d_bodies:
                sk_c = QColor(self.cfg.layer_colors.get("F.SilkS" if comp.layer == "F.Cu" else "B.SilkS", "#dce6f0"))
                sk_c.setAlpha(210 if comp.layer == self.active_layer else 120)
                p.setPen(QPen(QColor("#58a6ff") if comp.ref == self.selected_ref else sk_c, 2.2 if comp.ref == self.selected_ref else 1.1))
                p.setBrush(QBrush(QColor(22, 27, 34, 155 if self.cfg.show_3d_bodies else 65)))
                p.drawRect(rect)

            if self.cfg.show_pads:
                for pin in comp.pins:
                    ppt = self._w2s(pin.x, pin.y)
                    pw, ph = max(2.0, pin.size_x * self.zoom), max(2.0, pin.size_y * self.zoom)
                    if pin.net in self.packet_nets:
                        pc = QColor("#00f5d4")
                    elif self.highlighted_net and pin.net == self.highlighted_net:
                        pc = QColor("#ffef5a")
                    elif self.view_mode == "Animated Current Flow":
                        pc = self._power_flow_color(pin.net) if self._is_animated_flow_net(pin.net) else QColor("#3a4653")
                    else:
                        pc = QColor("#d4af37")
                    p.setPen(Qt.NoPen); p.setBrush(QBrush(pc))
                    if pin.is_tht:
                        r = max(pw, ph) / 2.0
                        p.drawEllipse(ppt, r, r)
                        p.setBrush(QBrush(QColor("#0d1015"))); p.drawEllipse(ppt, r * 0.5, r * 0.5)
                    else:
                        p.drawRoundedRect(QRectF(ppt.x() - pw / 2, ppt.y() - ph / 2, pw, ph), 1.4, 1.4)

            if self.cfg.show_labels and self.zoom >= 7.0:
                p.setPen(QColor("#f0f6fc"))
                p.setFont(QFont("Monospace", max(6, min(9, int(self.zoom * 0.5)))))
                p.drawText(rect.adjusted(-6, -8, 6, 8), Qt.AlignCenter, comp.ref)

            ev = self._stress_by_ref.get(comp.ref)
            if ev and ev.severity == "CRITICAL":
                pulse = 3.5 + 3.5 * math.sin(self._anim_phase * 2.0 * math.pi)
                p.setPen(QPen(QColor("#ff2a2a"), 2.4))
                p.setBrush(QBrush(QColor(255, 30, 30, 80)))
                p.drawRect(rect.adjusted(-pulse, -pulse, pulse, pulse))
                p.setPen(QColor("#ffffff"))
                p.setFont(QFont("Sans", 8, QFont.Bold))
                p.drawText(rect.topLeft() + QPointF(0, -4), f"POP #{ev.rank} {comp.ref}")

        # 6b. Clearance Violation Markers
        for viol in self.board.clearance_violations:
            if viol.layer not in self.visible_layers:
                continue
            vpt = self._w2s(*viol.xy)
            p.setPen(QPen(QColor("#f85149"), 2.0))
            p.setBrush(QBrush(QColor(248, 81, 73, 55)))
            p.drawEllipse(vpt, 7.0, 7.0)

        # 7. Thermal Heatmap Overlay (EXACTLY MIRRORED when Flip Bottom is ON!)
        if self.view_mode == "Thermal Heatmap" and self._thermal_pixmap:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            pm = self._thermal_pixmap.transformed(QTransform().scale(-1, 1)) if self.flip_bottom else self._thermal_pixmap
            p.drawPixmap(board_rect.toRect(), pm)
            if self.board.thermal:
                hx, hy = self.board.thermal.hotspot_xy
                hpt = self._w2s(hx, hy)
                p.setPen(QPen(QColor("#ffffff"), 2)); p.setBrush(Qt.NoBrush); p.drawEllipse(hpt, 8, 8)
                p.setFont(QFont("Monospace", 9, QFont.Bold))
                p.drawText(hpt + QPointF(10, -4), f"MAX {self.board.thermal.max_temp_c:.1f}°C")

        self._draw_legend(p)

        # 8. Floating Component Hover Card right next to cursor
        if self._hover_comp and not self._panning:
            c = self._hover_comp
            tc = self.board.thermal.comp_temps.get(c.ref, self.cfg.ambient_temp_c) if self.board.thermal else 0.0
            pw = scaled_comp_power(c, self.cfg.sim_vin_v, self.cfg.sim_iload_a)
            power_nets = {
                pin.net for pin in c.pins
                if pin.net and classify_net(pin.net, self.board, self.cfg) == "POWER_FLAG"
            }
            net_i = max(
                ((net, simulated_net_current_a(net, self.board, self.cfg)) for net in power_nets),
                key=lambda item: item[1],
                default=("signal", 0.02),
            )
            ev = self._stress_by_ref.get(c.ref)
            dur = f"{self.cfg.sim_duration_min/60:.1f}h" if self.cfg.sim_duration_min >= 60 else f"{self.cfg.sim_duration_min:.0f}m"
            lines = [
                f"{c.ref} — {c.value}",
                f"Type: {c.category} | Layer: {c.layer}",
                f"Temp: {tc:.1f} °C (@ {self.cfg.sim_vin_v:.1f}V, {self.cfg.sim_iload_a:.1f}A, {dur})",
                f"Power: {pw:.3f} W | Power-net I≈{net_i[1]:.2f} A ({net_i[0]}) | Vmax: {c.voltage_rating_v or '-'} V",
            ]
            if ev:
                lines.append(f"#{ev.rank} {ev.reason}")
            tw, th = 290, 17 * len(lines) + 12
            tx = min(self.width() - tw - 10, self._hover_pos.x() + 16)
            ty = min(self.height() - th - 10, self._hover_pos.y() + 16)
            p.setBrush(QBrush(QColor(18, 22, 29, 240)))
            p.setPen(QPen(QColor("#f85149") if (ev and ev.severity == "CRITICAL") else QColor("#58a6ff"), 1.5))
            p.drawRoundedRect(QRectF(tx, ty, tw, th), 6, 6)
            p.setFont(QFont("Monospace", 8))
            for i, ln in enumerate(lines):
                p.setPen(QColor("#ff7b72") if ln.startswith("#") else (QColor("#ffffff") if i == 0 else QColor("#c9d1d9")))
                p.drawText(QPointF(tx + 8, ty + 17 + i * 17), ln)