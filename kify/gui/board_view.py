from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QGraphicsEllipseItem, QGraphicsRectItem, QGraphicsScene,
    QGraphicsSimpleTextItem, QGraphicsView,
)

from ..models import BoardModel, CheckResult


class BoardView(QGraphicsView):
    """Interactive 2D PCB & Net Wiring Preview with zoom/pan and PASS/WARN/FAIL overlays."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setBackgroundBrush(QBrush(QColor("#14171c")))

    def wheelEvent(self, event):
        factor = 1.18 if event.angleDelta().y() > 0 else 1 / 1.18
        self.scale(factor, factor)

    def render_board(self, board: BoardModel, results: list[CheckResult]):
        self.scene.clear()
        status_by_ref: dict[str, str] = {}
        rank = {"PASS": 1, "WARN": 2, "FAIL": 3}
        for r in results:
            tokens = r.target.replace("(", " ").replace(")", " ").replace("/", " ").split()
            for ref in tokens:
                if ref in board.components:
                    prev = status_by_ref.get(ref, "PASS")
                    if rank.get(r.severity, 0) >= rank.get(prev, 0):
                        status_by_ref[ref] = r.severity

        scale = 12.0  # px per mm

        # 1. Copper tracks
        for tr in board.tracks:
            color = QColor("#c93c37") if tr.layer == "F.Cu" else (QColor("#2f81f7") if tr.layer == "B.Cu" else QColor("#d29922"))
            color.setAlpha(130)
            pen = QPen(color, max(1.0, tr.width_mm * scale))
            pen.setCapStyle(Qt.RoundCap)
            self.scene.addLine(
                tr.start[0] * scale, tr.start[1] * scale,
                tr.end[0] * scale, tr.end[1] * scale, pen
            )

        # 2. Components & Pads
        color_map = {
            "PASS": QColor("#2ea043"),
            "WARN": QColor("#d29922"),
            "FAIL": QColor("#f85149"),
            "NONE": QColor("#6e7681"),
        }

        for comp in board.components.values():
            sev = status_by_ref.get(comp.ref, "NONE")
            c = color_map[sev]
            w = 34 if comp.category in ("ic", "buck_regulator", "sensor_ic") else 18
            h = 24 if comp.category in ("ic", "buck_regulator", "sensor_ic") else 12
            rect = QGraphicsRectItem(comp.x * scale - w / 2, comp.y * scale - h / 2, w, h)
            rect.setPen(QPen(c, 2))
            fill = QColor(c)
            fill.setAlpha(60)
            rect.setBrush(QBrush(fill))
            rect.setToolTip(
                f"{comp.ref} ({comp.value})\nCategory: {comp.category}\n"
                f"Layer: {comp.layer}\nDatasheet: {comp.datasheet_part or 'Auto-Passive'}\nStatus: {sev}"
            )
            self.scene.addItem(rect)

            lbl = QGraphicsSimpleTextItem(f"{comp.ref}\n{comp.value[:12]}")
            lbl.setBrush(QBrush(QColor("#e6edf3")))
            lbl.setFont(QFont("Monospace", 6))
            lbl.setPos(comp.x * scale - w / 2, comp.y * scale - h / 2)
            self.scene.addItem(lbl)

            for p in comp.pins:
                dot = QGraphicsEllipseItem(p.x * scale - 2.5, p.y * scale - 2.5, 5, 5)
                dot.setBrush(QBrush(QColor("#f0f6fc")))
                dot.setPen(QPen(Qt.NoPen))
                dot.setToolTip(f"{comp.ref}.{p.number} ({p.name})\nRole: {p.role}\nNet: {p.net}")
                self.scene.addItem(dot)

        bounds = self.scene.itemsBoundingRect()
        if not bounds.isNull():
            self.fitInView(bounds.adjusted(-30, -30, 30, 30), Qt.KeepAspectRatio)