import math
from typing import Dict, List, Optional, Set

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

from ..config import KifyConfig
from ..models import BoardModel, CheckResult, Component
from .theme import impedance_color, thermal_color


class Board2DWidget(QWidget):
    """Exact-alignment KiCad-style 2D multi-layer PCB renderer with CAD mouse controls."""

    cursorMoved = Signal(float, float, str)
    componentInspected = Signal(object)

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: Optional[BoardModel] = None
        self.results: List[CheckResult] = []
        self.visible_layers: Set[str] = {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}
        self.view_mode: str = "Standard KiCad"
        self.highlighted_net: Optional[str] = None
        self.selected_ref: Optional[str] = None
        self.flip_bottom: bool = False

        self.zoom: float = 12.0
        self.pan_x: float = 0.0
        self.pan_y: float = 0.0
        self._panning = False
        self._last_pos = QPointF()
        self._status_by_ref: Dict[str, str] = {}
        self._thermal_pixmap: Optional[QPixmap] = None
        self._anim_phase: float = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick_anim)
        self._timer.start(45)
        self.setMouseTracking(True)

    def set_data(self, board: BoardModel, results: List[CheckResult]):
        self.board, self.results = board, results
        self.refresh_overlays()
        self.fit_board()

    def refresh_overlays(self):
        self._status_by_ref.clear()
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
                t_min, t_max = self.board.thermal.min_temp_c, self.board.thermal.max_temp_c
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
        if self.board and self.view_mode == "Animated Current Flow":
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
        if self._panning:
            d = pos - self._last_pos
            self.pan_x += d.x()
            self.pan_y += d.y()
            self._last_pos = pos
            self.update()
            return
        if not self.board:
            return
        wx, wy = self._s2w(pos)
        hit = self._hit_component(wx, wy)
        if hit:
            self.componentInspected.emit(hit)
        self.cursorMoved.emit(wx, wy, self._probe_at(wx, wy, hit))

    def _hit_component(self, wx: float, wy: float) -> Optional[Component]:
        if not self.board:
            return None
        for c in self.board.components.values():
            if not c.visible or c.layer not in self.visible_layers:
                continue
            if c.min_x - 0.3 <= wx <= c.max_x + 0.3 and c.min_y - 0.3 <= wy <= c.max_y + 0.3:
                return c
        return None

    def _probe_at(self, wx: float, wy: float, hit: Optional[Component]) -> str:
        if not self.board:
            return ""
        if hit:
            t_s = f" | T={self.board.thermal.comp_temps[hit.ref]:.1f}°C" if (self.board.thermal and hit.ref in self.board.thermal.comp_temps) else ""
            return f"{hit.ref} ({hit.value}) [{hit.layer}] P={hit.power_dissipation_w:.2f}W{t_s}"
        best_tr, best_d = None, 0.8
        for tr in self.board.tracks:
            if tr.layer not in self.visible_layers:
                continue
            d = self._pt_seg_dist(wx, wy, tr.start[0], tr.start[1], tr.end[0], tr.end[1])
            if d < best_d:
                best_d, best_tr = d, tr
        if best_tr:
            return (f"Track [{best_tr.layer}] Net={best_tr.net} | w={best_tr.width_mm:.2f}mm | "
                    f"Z0={best_tr.impedance_ohm:.1f}Ω | Imax={best_tr.max_current_a:.2f}A | "
                    f"Isim={best_tr.sim_current_a:.2f}A | R={best_tr.resistance_mohm:.1f}mΩ")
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

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0d1015"))
        if not self.board:
            p.setPen(QColor("#6e7681"))
            p.setFont(QFont("Sans", 13))
            p.drawText(self.rect(), Qt.AlignCenter, "Open a .kicad_pcb file to inspect layout, filled zones, impedance & thermal maps")
            return

        out = self.board.outline
        # 1. Configurable KiCad CAD Grid
        if self.cfg.show_grid and self.zoom >= 3.5:
            step = max(0.5, self.cfg.grid_mm)
            while step * self.zoom < 10.0:
                step *= 2.0
            x0, y0 = self._s2w(QPointF(0, 0))
            x1, y1 = self._s2w(QPointF(self.width(), self.height()))
            gx_min, gx_max = min(x0, x1), max(x0, x1)
            gy_min, gy_max = min(y0, y1), max(y0, y1)
            gx = math.floor(gx_min / step) * step
            p.setPen(QPen(QColor("#1a2029"), 1.0))
            while gx <= gx_max:
                sx = self._w2s(gx, 0).x()
                p.drawLine(QPointF(sx, 0), QPointF(sx, self.height()))
                gx += step
            gy = math.floor(gy_min / step) * step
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

        # 3. Filled Copper Zones
        if self.cfg.show_zones:
            z_alpha = int(self.cfg.zone_opacity * 255)
            for layer in draw_order:
                if layer not in self.visible_layers:
                    continue
                base_c = QColor(self.cfg.layer_colors.get(layer, "#64748b"))
                for z in self.board.zones:
                    if z.layer != layer:
                        continue
                    zc = QColor("#ffef5a") if (self.highlighted_net and z.net == self.highlighted_net) else QColor(base_c)
                    zc.setAlpha(min(180, z_alpha + 70) if (self.highlighted_net and z.net == self.highlighted_net) else (20 if self.highlighted_net else z_alpha))
                    p.setBrush(QBrush(zc))
                    p.setPen(Qt.NoPen)
                    p.drawPolygon(QPolygonF([self._w2s(x, y) for x, y in z.points]))

        # 4. Multi-Layer Tracks
        alpha_tr = int(self.cfg.track_opacity * 255)
        for layer in draw_order:
            if layer not in self.visible_layers:
                continue
            for tr in self.board.tracks:
                if tr.layer != layer:
                    continue
                if self.view_mode == "Impedance (Z₀ Ω)":
                    c = impedance_color(tr.impedance_ohm, self.cfg.target_impedance_ohm)
                elif self.view_mode == "Current Density":
                    c = thermal_color(tr.current_density_a_mm2, 0.0, 45.0)
                elif self.view_mode == "Thermal Heatmap":
                    c = thermal_color(self.cfg.ambient_temp_c + tr.temp_rise_c, self.cfg.ambient_temp_c, self.cfg.thermal_fail_c)
                else:
                    c = QColor(self.cfg.layer_colors.get(layer, "#94a3b8"))
                if self.highlighted_net:
                    c = QColor("#ffef5a") if tr.net == self.highlighted_net else QColor(c.red(), c.green(), c.blue(), 35)
                else:
                    c.setAlpha(alpha_tr)
                pen = QPen(c, max(1.2, tr.width_mm * self.zoom))
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                p1, p2 = self._w2s(*tr.start), self._w2s(*tr.end)
                p.drawLine(p1, p2)

                if self.view_mode == "Animated Current Flow" and tr.sim_current_a >= 0.25:
                    if not self.highlighted_net or tr.net == self.highlighted_net:
                        f = self._anim_phase
                        p.setPen(Qt.NoPen)
                        p.setBrush(QBrush(QColor("#ffe66d")))
                        rad = max(2.2, min(5.5, tr.sim_current_a * 0.85))
                        p.drawEllipse(QPointF(p1.x() + (p2.x() - p1.x()) * f, p1.y() + (p2.y() - p1.y()) * f), rad, rad)

        # 5. Vias
        if self.cfg.show_vias:
            for v in self.board.vias:
                pt = self._w2s(v.x, v.y)
                r_out, r_in = max(1.8, (v.size_mm / 2.0) * self.zoom), max(0.8, (v.drill_mm / 2.0) * self.zoom)
                vc = QColor("#ffef5a") if (self.highlighted_net and v.net == self.highlighted_net) else QColor(self.cfg.layer_colors.get("Via", "#c8d1dc"))
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(vc))
                p.drawEllipse(pt, r_out, r_out)
                p.setBrush(QBrush(QColor("#0d1015")))
                p.drawEllipse(pt, r_in, r_in)

        # 6. Components (Exact World-Space Box) & Rotated Pads
        status_colors = {"PASS": QColor("#2ea043"), "WARN": QColor("#d29922"), "FAIL": QColor("#f85149"), "NONE": QColor("#8b949e")}
        for comp in self.board.components.values():
            if not comp.visible or comp.layer not in self.visible_layers:
                continue
            rect = QRectF(self._w2s(comp.min_x, comp.min_y), self._w2s(comp.max_x, comp.max_y)).normalized()

            if self.view_mode == "Verification Status":
                sc = status_colors[self._status_by_ref.get(comp.ref, "NONE")]
                p.setPen(QPen(sc, 2.0))
                p.setBrush(QBrush(QColor(sc.red(), sc.green(), sc.blue(), 80)))
                p.drawRect(rect)
            elif self.cfg.show_silkscreen or self.cfg.show_3d_bodies:
                sk_c = QColor(self.cfg.layer_colors.get("F.SilkS" if comp.layer == "F.Cu" else "B.SilkS", "#dce6f0"))
                sk_c.setAlpha(200)
                p.setPen(QPen(QColor("#58a6ff") if comp.ref == self.selected_ref else sk_c, 2.0 if comp.ref == self.selected_ref else 1.1))
                p.setBrush(QBrush(QColor(22, 27, 34, 155 if self.cfg.show_3d_bodies else 65)))
                p.drawRect(rect)

            if self.cfg.show_pads:
                for pin in comp.pins:
                    ppt = self._w2s(pin.x, pin.y)
                    pw, ph = max(2.0, pin.size_x * self.zoom), max(2.0, pin.size_y * self.zoom)
                    pc = QColor("#ffef5a") if (self.highlighted_net and pin.net == self.highlighted_net) else QColor("#d4af37")
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(pc))
                    if pin.is_tht:
                        r = max(pw, ph) / 2.0
                        p.drawEllipse(ppt, r, r)
                        p.setBrush(QBrush(QColor("#0d1015")))
                        p.drawEllipse(ppt, r * 0.5, r * 0.5)
                    else:
                        p.drawRoundedRect(QRectF(ppt.x() - pw / 2, ppt.y() - ph / 2, pw, ph), 1.4, 1.4)

            if self.cfg.show_labels and self.zoom >= 7.0:
                p.setPen(QColor("#f0f6fc"))
                p.setFont(QFont("Monospace", max(6, min(9, int(self.zoom * 0.5)))))
                p.drawText(rect.adjusted(-6, -8, 6, 8), Qt.AlignCenter, comp.ref)

        # 7. Thermal Heatmap Overlay
        if self.view_mode == "Thermal Heatmap" and self._thermal_pixmap:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(board_rect.toRect(), self._thermal_pixmap)
            if self.board.thermal:
                hx, hy = self.board.thermal.hotspot_xy
                hpt = self._w2s(hx, hy)
                p.setPen(QPen(QColor("#ffffff"), 2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(hpt, 8, 8)
                p.setFont(QFont("Monospace", 9, QFont.Bold))
                p.drawText(hpt + QPointF(10, -4), f"MAX {self.board.thermal.max_temp_c:.1f}°C")

        # 8. HUD
        box = QRectF(12, 12, 290, 56)
        p.setBrush(QBrush(QColor(15, 18, 24, 215)))
        p.setPen(QPen(QColor("#30363d"), 1))
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QColor("#e6edf3"))
        p.setFont(QFont("Sans", 9, QFont.Bold))
        p.drawText(box.adjusted(10, 6, -10, -28), Qt.AlignLeft, f"{self.view_mode} | Grid: {self.cfg.grid_mm} mm")
        p.setPen(QColor("#94a3b8"))
        p.setFont(QFont("Monospace", 8))
        p.drawText(box.adjusted(10, 28, -10, -4), Qt.AlignLeft, f"Vin={self.cfg.sim_vin_v:.1f}V  Iload={self.cfg.sim_iload_a:.1f}A  Tamb={self.cfg.ambient_temp_c:.0f}°C")