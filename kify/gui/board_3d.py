import math
from typing import Optional, Set

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from ..config import KifyConfig
from ..models import BoardModel, Component
from .theme import impedance_color, thermal_color


class Board3DWidget(QWidget):
    """Interactive 3D & Exploded Multi-Layer PCB Renderer with hover/click component inspection."""

    componentInspected = Signal(object)
    legendConfigureRequested = Signal()

    def __init__(self, cfg: KifyConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.board: Optional[BoardModel] = None
        self.visible_layers: Set[str] = {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}
        self.render_mode: str = "3D Standard"
        self.explode_mm: float = 0.0
        self.selected_ref: Optional[str] = None

        self.yaw: float = -35.0
        self.pitch: float = 52.0
        self.zoom: float = 9.0
        self._dragging = False
        self._last_pos = QPointF()
        self._anim_phase: float = 0.0
        self._hit_polys: list[tuple[QPolygonF, Component]] = []
        self._legend_rect = QRectF()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(45)
        self.setMouseTracking(True)

    def set_board(self, board: BoardModel):
        self.board = board
        self.update()

    def set_preset(self, preset: str):
        if preset == "Top":
            self.yaw, self.pitch, self.explode_mm = 0.0, 0.0, 0.0
        elif preset == "Front / Side":
            self.yaw, self.pitch = 0.0, 78.0
        elif preset == "Bottom":
            self.yaw, self.pitch, self.explode_mm = 180.0, 175.0, 0.0
        elif preset == "Isometric 3D":
            self.yaw, self.pitch, self.explode_mm = -35.0, 52.0, 0.0
        elif preset == "Exploded Stackup":
            self.yaw, self.pitch, self.explode_mm = -32.0, 62.0, 10.0
        self.update()

    def _tick(self):
        if self.board and self.render_mode == "3D Current Flow":
            self._anim_phase = (self._anim_phase + 0.045 * self.cfg.anim_speed) % 1.0
            self.update()

    def wheelEvent(self, event):
        factor = 1.12 if event.angleDelta().y() > 0 else 1.0 / 1.12
        self.zoom = max(2.5, min(35.0, self.zoom * factor))
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position()
            if self._legend_rect.contains(pos):
                self.legendConfigureRequested.emit()
                return
            for poly, comp in reversed(self._hit_polys):
                if poly.containsPoint(pos, Qt.OddEvenFill):
                    self.selected_ref = comp.ref
                    self.componentInspected.emit(comp)
                    self.update()
                    return
            self._dragging = True
            self._last_pos = pos
        elif event.button() in (Qt.MiddleButton, Qt.RightButton):
            self._dragging = True
            self._last_pos = event.position()

    def mouseReleaseEvent(self, event):
        self._dragging = False

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._dragging:
            d = pos - self._last_pos
            self.yaw = (self.yaw + d.x() * 0.55) % 360.0
            self.pitch = max(0.0, min(180.0, self.pitch + d.y() * 0.45))
            self._last_pos = pos
            self.update()
            return
        if self._legend_rect.contains(pos):
            self.setCursor(Qt.PointingHandCursor)
            return
        self.setCursor(Qt.ArrowCursor)
        for poly, comp in reversed(self._hit_polys):
            if poly.containsPoint(pos, Qt.OddEvenFill):
                self.componentInspected.emit(comp)
                return

    def _project(self, x: float, y: float, z: float) -> QPointF:
        assert self.board is not None
        cx = self.board.outline.min_x + self.board.outline.width / 2.0
        cy = self.board.outline.min_y + self.board.outline.height / 2.0
        px, py = x - cx, y - cy
        ry = math.radians(self.yaw)
        x1 = px * math.cos(ry) - py * math.sin(ry)
        y1 = px * math.sin(ry) + py * math.cos(ry)
        rp = math.radians(self.pitch)
        y2 = y1 * math.cos(rp) - z * math.sin(rp)
        return QPointF(self.width() / 2.0 + x1 * self.zoom, self.height() / 2.0 + y2 * self.zoom)

    def _layer_z(self, idx: int, total: int) -> float:
        return ((total - 1) / 2.0 - idx) * (0.55 + self.explode_mm)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#0b0e14"))
        self._hit_polys.clear()
        if not self.board:
            p.setPen(QColor("#6e7681"))
            p.setFont(QFont("Sans", 13))
            p.drawText(self.rect(), Qt.AlignCenter, "Open a .kicad_pro or .kicad_pcb file to render 3D & Exploded Multi-Layer View")
            return

        layers = self.board.copper_layers
        n_lay = len(layers)
        out = self.board.outline
        indices = list(range(n_lay - 1, -1, -1)) if self.pitch <= 90.0 else list(range(n_lay))
        t_lo, t_hi = self.cfg.resolve_thermal_legend_range(self.board)
        z_lo, z_hi = self.cfg.resolve_impedance_legend_range(self.board)

        if self.explode_mm > 0.5 and self.cfg.show_vias:
            z_top, z_bot = self._layer_z(0, n_lay), self._layer_z(n_lay - 1, n_lay)
            p.setPen(QPen(QColor(190, 200, 215, 95), 1.0, Qt.DashLine))
            for v in self.board.vias[::2]:
                p.drawLine(self._project(v.x, v.y, z_top), self._project(v.x, v.y, z_bot))

        for idx in indices:
            lname = layers[idx]
            if lname not in self.visible_layers:
                continue
            z = self._layer_z(idx, n_lay)
            corners = [
                self._project(out.min_x, out.min_y, z), self._project(out.max_x, out.min_y, z),
                self._project(out.max_x, out.max_y, z), self._project(out.min_x, out.max_y, z),
            ]
            sub_c = QColor(self.cfg.solder_mask_color) if lname in ("F.Cu", "B.Cu") else QColor("#2a2618")
            sub_c.setAlpha(185 if self.explode_mm > 0.2 else 235)
            p.setBrush(QBrush(sub_c))
            p.setPen(QPen(QColor(self.cfg.layer_colors.get(lname, "#94a3b8")), 1.6))
            p.drawPolygon(QPolygonF(corners))

            # Full exact KiCad filled_polygon vertices (no decimation) with OddEvenFill so cutouts stay clean
            if self.cfg.show_zones:
                base_zc = QColor(self.cfg.layer_colors.get(lname, "#64748b"))
                zc = QColor(base_zc)
                zc.setAlpha(int(self.cfg.zone_opacity * 235))
                edge_c = QColor(base_zc)
                edge_c.setAlpha(110)
                p.setBrush(QBrush(zc))
                p.setPen(QPen(edge_c, 0.6))
                for zn in self.board.zones:
                    if zn.layer == lname and len(zn.points) >= 3:
                        poly_3d = QPolygonF([self._project(x, y, z + 0.02) for x, y in zn.points])
                        p.drawPolygon(poly_3d, Qt.OddEvenFill)

            # Render keepout / antenna areas on matching layer
            for ko in self.board.keepouts:
                if ko.layer == lname and len(ko.points) >= 3:
                    p.setBrush(QBrush(QColor(248, 81, 73, 55), Qt.BDiagPattern))
                    p.setPen(QPen(QColor("#f85149"), 1.2, Qt.DashLine))
                    p.drawPolygon(QPolygonF([self._project(x, y, z + 0.03) for x, y in ko.points]), Qt.OddEvenFill)

            if self.explode_mm > 1.0:
                p.setPen(QColor(self.cfg.layer_colors.get(lname, "#e6edf3")))
                p.setFont(QFont("Monospace", 9, QFont.Bold))
                th_um = self.board.copper_thickness_mm.get(lname, 0.035) * 1000
                p.drawText(self._project(out.max_x + 1.5, out.min_y + 2.0, z), f"{lname} ({th_um:.0f}µm)")

            if self.render_mode == "3D Thermal" and self.board.thermal and lname in ("F.Cu", "B.Cu"):
                self._draw_3d_thermal(p, z)

            for tr in self.board.tracks:
                if tr.layer != lname:
                    continue
                if self.render_mode == "3D Impedance":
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
                elif self.render_mode == "3D Thermal":
                    c = thermal_color(self.cfg.ambient_temp_c + tr.temp_rise_c, t_lo, t_hi)
                else:
                    c = QColor(self.cfg.layer_colors.get(lname, "#cbd5e1"))
                c.setAlpha(215)
                p.setPen(QPen(c, max(1.0, tr.width_mm * self.zoom * 0.75)))
                p1, p2 = self._project(tr.start[0], tr.start[1], z + 0.05), self._project(tr.end[0], tr.end[1], z + 0.05)
                p.drawLine(p1, p2)
                if self.render_mode == "3D Current Flow" and tr.sim_current_a >= self.cfg.legend_flow_min_a:
                    f = self._anim_phase
                    trail_start = max(0.0, f - 0.18)
                    flow_pen = QPen(QColor("#ffe66d"), 3.0)
                    flow_pen.setCapStyle(Qt.RoundCap)
                    p.setPen(flow_pen)
                    p.drawLine(
                        QPointF(p1.x() + (p2.x() - p1.x()) * trail_start,
                                p1.y() + (p2.y() - p1.y()) * trail_start),
                        QPointF(p1.x() + (p2.x() - p1.x()) * f,
                                p1.y() + (p2.y() - p1.y()) * f),
                    )

            if self.cfg.show_3d_bodies and lname in ("F.Cu", "B.Cu"):
                z_dir = 1.0 if lname == "F.Cu" else -1.0
                for comp in self.board.components.values():
                    if not comp.visible or comp.layer != lname:
                        continue
                    self._draw_3d_box(p, comp, z, self._comp_height_mm(comp.category) * z_dir)

        hud = QRectF(12, 12, 315, 54)
        p.setBrush(QBrush(QColor(15, 18, 24, 215)))
        p.setPen(QPen(QColor("#30363d"), 1))
        p.drawRoundedRect(hud, 6, 6)
        p.setPen(QColor("#e6edf3"))
        p.setFont(QFont("Sans", 9, QFont.Bold))
        p.drawText(hud.adjusted(10, 6, -10, -26), Qt.AlignLeft, f"{self.render_mode} | Explode: {self.explode_mm:.1f} mm")
        p.setPen(QColor("#94a3b8"))
        p.setFont(QFont("Monospace", 8))
        p.drawText(hud.adjusted(10, 28, -10, -4), Qt.AlignLeft, f"Yaw={self.yaw:.0f}° Pitch={self.pitch:.0f}° | Click=Inspect Drag=Orbit")
        self._draw_legend(p)

    def _draw_3d_thermal(self, p: QPainter, z: float):
        assert self.board and self.board.thermal
        grid = self.board.thermal.grid
        ny, nx = len(grid), len(grid[0])
        out = self.board.outline
        step = max(1, nx // 24)
        t_min, t_max = self.cfg.resolve_thermal_legend_range(self.board)
        p.setPen(Qt.NoPen)
        for y in range(0, ny - step, step):
            for x in range(0, nx - step, step):
                t_val = grid[y][x]
                c = thermal_color(t_val, t_min, t_max)
                c.setAlpha(155)
                x0, x1 = out.min_x + (x / nx) * out.width, out.min_x + ((x + step) / nx) * out.width
                y0, y1 = out.min_y + (y / ny) * out.height, out.min_y + ((y + step) / ny) * out.height
                dz = max(0.0, min(1.0, (t_val - t_min) / max(1.0, t_max - t_min))) * 2.5
                p.setBrush(QBrush(c))
                p.drawPolygon(QPolygonF([
                    self._project(x0, y0, z + 0.1 + dz), self._project(x1, y0, z + 0.1 + dz),
                    self._project(x1, y1, z + 0.1 + dz), self._project(x0, y1, z + 0.1 + dz),
                ]))

    @staticmethod
    def _comp_height_mm(cat: str) -> float:
        return {
            "connector": 5.5, "inductor": 3.5, "mcu": 2.4, "mosfet": 2.3,
            "schottky_diode": 2.2, "tvs_diode": 2.0, "buck_regulator": 1.7,
            "led": 1.6, "fuse": 2.2, "capacitor": 1.1, "resistor": 0.6,
        }.get(cat, 1.3)

    def _draw_legend(self, painter: QPainter):
        if self.render_mode == "3D Impedance":
            target = self.cfg.target_impedance_ohm
            if self.cfg.legend_impedance_mode == "target":
                tol = self.cfg.legend_impedance_tol_pct / 100.0
                entries = [
                    (impedance_color(target * (1.0 - 2.6 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"Low < {target * (1.0 - 2.5 * tol):.1f} Ω"),
                    (impedance_color(target * (1.0 - 1.5 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"Below {target * (1.0 - 2.5 * tol):.1f}–{target * (1.0 - tol):.1f} Ω"),
                    (impedance_color(target, target, self.cfg.legend_impedance_tol_pct),
                     f"Target {target:.1f} Ω ±{self.cfg.legend_impedance_tol_pct:.0f}%"),
                    (impedance_color(target * (1.0 + 1.5 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"Above {target * (1.0 + tol):.1f}–{target * (1.0 + 2.8 * tol):.1f} Ω"),
                    (impedance_color(target * (1.0 + 3.0 * tol), target, self.cfg.legend_impedance_tol_pct),
                     f"High > {target * (1.0 + 2.8 * tol):.1f} Ω"),
                ]
            else:
                z_lo, z_hi = self.cfg.resolve_impedance_legend_range(self.board)
                step = (z_hi - z_lo) / 4.0
                entries = [
                    (impedance_color(z_lo + i * step, target, z_min=z_lo, z_max=z_hi), f"{z_lo + i * step:.1f} Ω")
                    for i in range(5)
                ]
            title = f"Z₀ ({self.cfg.legend_impedance_mode}, Ω)"
        elif self.render_mode == "3D Thermal":
            low, high = self.cfg.resolve_thermal_legend_range(self.board)
            mid = (low + high) / 2.0
            entries = [
                (thermal_color(low, low, high), f"{low:.1f} °C (min)"),
                (thermal_color(mid, low, high), f"{mid:.1f} °C"),
                (thermal_color(high, low, high), f"{high:.1f} °C (peak)"),
            ]
            title = f"Temp ({self.cfg.legend_thermal_mode}, °C)"
        elif self.render_mode == "3D Current Flow":
            entries = [
                (QColor("#ffe66d"), f"Animated >= {self.cfg.legend_flow_min_a:.2f} A"),
                (QColor("#94a3b8"), "Copper route"),
            ]
            title = "Current flow"
        else:
            entries = [
                (QColor(self.cfg.layer_colors.get(layer, "#94a3b8")), layer)
                for layer in self.board.copper_layers
                if layer in self.visible_layers
            ] if self.board else []
            title = "Visible copper layers"

        width = 270
        height = 30 + 19 * len(entries)
        x = max(8, self.width() - width - 10)
        y = 78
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

    def _draw_3d_box(self, p: QPainter, comp: Component, z0: float, dz: float):
        x0, x1, y0, y1 = comp.min_x, comp.max_x, comp.min_y, comp.max_y
        z1 = z0 + dz
        b = [self._project(x0, y0, z0), self._project(x1, y0, z0), self._project(x1, y1, z0), self._project(x0, y1, z0)]
        t = [self._project(x0, y0, z1), self._project(x1, y0, z1), self._project(x1, y1, z1), self._project(x0, y1, z1)]

        if self.render_mode == "3D Thermal" and self.board and self.board.thermal:
            t_lo, t_hi = self.cfg.resolve_thermal_legend_range(self.board)
            body_c = thermal_color(self.board.thermal.comp_temps.get(comp.ref, self.cfg.ambient_temp_c), t_lo, t_hi)
        elif comp.category == "connector":
            body_c = QColor("#2c3e50")
        elif comp.category == "mcu":
            body_c = QColor("#9aa5b1")
        elif comp.category == "capacitor":
            body_c = QColor("#a67c52")
        elif comp.category in ("resistor", "shunt_resistor"):
            body_c = QColor("#1f242c")
        else:
            body_c = QColor("#2a313c")

        side_c = body_c.darker(135)
        p.setPen(QPen(QColor("#58a6ff") if comp.ref == self.selected_ref else QColor("#525d6e"), 1.6 if comp.ref == self.selected_ref else 0.7))
        p.setBrush(QBrush(side_c))
        for i in range(4):
            j = (i + 1) % 4
            p.drawPolygon(QPolygonF([b[i], b[j], t[j], t[i]]))

        top_poly = QPolygonF(t)
        p.setBrush(QBrush(body_c))
        p.drawPolygon(top_poly)
        self._hit_polys.append((top_poly, comp))