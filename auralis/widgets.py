"""Lightweight Qt widgets for Auralis's response and room views."""

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QVBoxLayout, QWidget)


MINT, BLUE, GOLD, PURPLE = "#78e5c4", "#8fa9ff", "#f5be84", "#c39aef"

STYLE = """
QWidget { color: #e8eef3; font-family: 'Segoe UI'; font-size: 14px; }
QMainWindow, QWidget#workspace, QScrollArea { background: #10161d; }
QScrollArea { border: 0; }
QScrollBar:vertical { background: #131d25; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #435b68; min-height: 35px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: #131d25; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: #435b68; min-width: 35px; border-radius: 4px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QFrame#sidebar, QFrame#transport { background: #141d26; }
QFrame#transport { border-top: 1px solid #2b3946; }
QFrame#card { background: #18232d; border: 1px solid #293947; border-radius: 12px; }
QLabel#brand { font-size: 26px; font-weight: 700; color: #f3f7f8; }
QLabel#brandMark { color: #0e211e; background: #78e5c4; font-size: 18px; font-weight: 800; border-radius: 8px; }
QLabel#title { font-size: 36px; font-weight: 650; color: #f4f7f8; }
QLabel#section { font-size: 19px; font-weight: 650; }
QLabel#value { font-size: 25px; font-weight: 650; color: #78e5c4; }
QLabel#hint { color: #a3b2c1; font-size: 13px; }
QLabel#route { color: #78e5c4; font-size: 13px; font-weight: 600; }
QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit {
    background: #101a22; border: 1px solid #354652; border-radius: 7px; padding: 8px 11px;
}
QPushButton { font-weight: 600; min-height: 18px; }
QPushButton:hover { background: #233c45; border-color: #6dada4; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: #78e5c4; }
QPushButton:disabled { color: #657685; background: #151e26; border-color: #263541; }
QPushButton#primary { background: #78e5c4; color: #122621; border-color: #78e5c4; }
QPushButton#primary:hover { background: #adf4df; }
QPushButton#primary:disabled { color: #627985; background: #233a40; border-color: #355056; }
QPushButton#navigation { text-align: left; border: 1px solid transparent; background: transparent; color: #b6c5d2; }
QPushButton#navigation:hover { background: #22313c; }
QPushButton#navigation:checked { background: #223737; border-color: #375752; color: #91ebcf; }
QPushButton#toggle:checked { color: #93e6d0; border-color: #42746c; background: #203632; }
QComboBox QAbstractItemView { background: #18232d; selection-background-color: #306462; }
QHeaderView::section { background: #1e2d38; color: #acbdca; border: 0; padding: 7px; }
QTableWidget, QListWidget { background: #111d26; alternate-background-color: #18262f;
    border: 1px solid #2b3d4a; border-radius: 7px; gridline-color: #263744;
    selection-background-color: #31534f; }
QProgressBar { background: #293440; border: 0; border-radius: 3px; min-height: 6px; max-height: 6px; }
QProgressBar::chunk { background: #78e5c4; border-radius: 3px; }
QSlider::groove:horizontal { height: 4px; background: #344957; border-radius: 2px; }
QSlider::handle:horizontal { width: 13px; margin: -5px 0; background: #78e5c4; border-radius: 6px; }
QTabWidget::pane { border: 1px solid #2c3d4a; border-radius: 8px; }
QTabBar::tab { background: #18232d; padding: 9px 16px; color: #a3b2c1; }
QTabBar::tab:selected { background: #243941; color: #99eace; }
QToolTip { color: #eaf6ef; background: #202f39; border: 1px solid #577b7e; }
"""


def label(text="", style="", wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    widget.setWordWrap(wrap)
    return widget


def button(text, callback, role=""):
    widget = QPushButton(text)
    widget.setObjectName(role)
    widget.clicked.connect(callback)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def card(title=None):
    widget = QFrame()
    widget.setObjectName("card")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(17, 15, 17, 15)
    layout.setSpacing(10)
    if title:
        layout.addWidget(label(title, "section"))
    return widget, layout


def form(parent):
    result = QFormLayout()
    result.setHorizontalSpacing(14)
    result.setVerticalSpacing(8)
    result.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    parent.addLayout(result)
    return result


def field(layout, title, initial=""):
    item = QLineEdit(initial)
    layout.addRow(title, item)
    return item


def choose(layout, title, options):
    item = QComboBox()
    item.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    item.setMinimumContentsLength(12)
    item.addItems(options)
    layout.addRow(title, item)
    return item


class Plot(QWidget):
    def __init__(self, logarithmic=True, y_unit="dB"):
        super().__init__()
        self.setMinimumHeight(235)
        self.setAccessibleName("Frequency response" if logarithmic else "Audio analysis plot")
        self.logarithmic = logarithmic
        self.y_unit = y_unit
        self.series = []
        self.ribbon = None
        self.cursor = None
        self.setMouseTracking(True)

    def show_series(self, *values, ribbon=None):
        self.series = values
        self.ribbon = ribbon
        self.cursor = None
        self.update()

    def mouseMoveEvent(self, event):
        self.cursor = event.position()
        self.update()

    def leaveEvent(self, event):
        self.cursor = None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#293b46"))
        painter.setBrush(QColor("#101920"))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        painter.setPen(QColor("#a3b2c1"))
        if not self.series:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Load a curve to inspect its response")
            return
        plot = QRectF(51, 17, self.width() - 69, self.height() - 65)
        low = min(float(x[0]) for _, x, _, _ in self.series)
        high = max(float(x[-1]) for _, x, _, _ in self.series)
        if high <= low:
            high = low + 1
        if self.logarithmic:
            low, high = math.log(low), math.log(high)
        bottom = min(float(np.min(values)) for _, _, values, _ in self.series)
        top = max(float(np.max(values)) for _, _, values, _ in self.series)
        if self.ribbon:
            _, center, spread, _ = self.ribbon
            bottom = min(bottom, float(np.min(center - spread)))
            top = max(top, float(np.max(center + spread)))
        step = 5 if self.y_unit == "dB" else max(1e-4, (top - bottom) / 4)
        bottom, top = step * math.floor(bottom / step), step * math.ceil(top / step) + step / 4
        if top - bottom < step * 2:
            top, bottom = top + step, bottom - step

        def xy(frequency, value):
            fx = math.log(frequency) if self.logarithmic else frequency
            return QPointF(plot.left() + (fx - low) / (high - low) * plot.width(),
                           plot.bottom() - (value - bottom) / (top - bottom) * plot.height())

        xs = (20, 40, 80, 160, 320, 640, 1000, 2000, 4000, 8000, 16000) if self.logarithmic else np.linspace(low, high, 6)
        for x in xs:
            tx = math.log(x) if self.logarithmic else x
            if low - 1e-8 <= tx <= high + 1e-8:
                point = xy(x, bottom)
                painter.setPen(QColor("#283943"))
                painter.drawLine(point, QPointF(point.x(), plot.top()))
                painter.setPen(QColor("#97aab8"))
                caption = f"{x / 1000:g}k" if self.logarithmic and x >= 1000 else f"{x:.3g}"
                painter.drawText(QRectF(point.x() - 24, plot.bottom() + 4, 48, 20), Qt.AlignmentFlag.AlignCenter, caption)
        for y in np.linspace(bottom, top - step / 4, min(9, max(3, int((top - bottom) / step) + 1))):
            point = xy(math.exp(low) if self.logarithmic else low, y)
            painter.setPen(QColor("#283943"))
            painter.drawLine(point, QPointF(plot.right(), point.y()))
            painter.setPen(QColor("#97aab8"))
            painter.drawText(QRectF(1, point.y() - 10, 44, 20), Qt.AlignmentFlag.AlignRight, f"{y:.3g}")
        if self.ribbon:
            frequency, center, spread, color = self.ribbon
            path = QPainterPath(xy(frequency[0], center[0] + spread[0]))
            for fx, upper in zip(frequency[1:], (center + spread)[1:]):
                path.lineTo(xy(fx, upper))
            for fx, lower in zip(frequency[::-1], (center - spread)[::-1]):
                path.lineTo(xy(fx, lower))
            path.closeSubpath()
            fill = QColor(color)
            fill.setAlpha(35)
            painter.fillPath(path, fill)
        legend_x = plot.left()
        for name, x, y, color in self.series:
            if len(x) > 4200:
                stride = 1 + len(x) // 4200
                x, y = x[::stride], y[::stride]
            path = QPainterPath()
            path.moveTo(xy(x[0], y[0]))
            for frequency, value in zip(x[1:], y[1:]):
                path.lineTo(xy(frequency, value))
            painter.setPen(QPen(QColor(color), 2.0))
            painter.drawPath(path)
            painter.drawLine(QPointF(legend_x, self.height() - 14), QPointF(legend_x + 14, self.height() - 14))
            painter.drawText(QPointF(legend_x + 20, self.height() - 9), name)
            legend_x += painter.fontMetrics().horizontalAdvance(name) + 36
        if self.cursor is not None and plot.contains(self.cursor):
            x = self.cursor.x()
            painter.setPen(QColor("#547080"))
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            v = low + (x - plot.left()) / plot.width() * (high - low)
            caption = f"{math.exp(v):,.0f} Hz" if self.logarithmic else f"{v:.4g}"
            painter.setPen(QColor("#d1e0e9"))
            painter.drawText(QPointF(min(x + 7, plot.right() - 60), plot.top() + 15), caption)


class RoomMap(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(235)
        self.setAccessibleName("Room pressure and placement map")
        self.scene = None

    def set_scene(self, room, mode, left, right, seats, candidate=None, exclusions=()):
        self.scene = room, mode, left, right, seats, candidate, exclusions
        self.update()

    def paintEvent(self, event):
        if self.scene is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        room, mode, left, right, seats, candidate, exclusions = self.scene
        width, depth, _ = room.dimensions
        scale = min((self.width() - 40) / width, (self.height() - 48) / depth)
        extent = QRectF((self.width() - width * scale) / 2, 12, width * scale, depth * scale)
        painter.fillRect(extent, QColor("#121e28"))

        def point(p):
            return QPointF(extent.x() + p[0] * scale, extent.y() + p[1] * scale)

        if mode is not None:
            nx, ny = 34, 25
            x, y = np.meshgrid((np.arange(nx) + 0.5) * width / nx, (np.arange(ny) + 0.5) * depth / ny)
            points = np.stack((x, y, np.full_like(x, seats[0][2])), axis=-1)
            intensity = room.pressure(mode, points)
            for iy, ix in np.ndindex(ny, nx):
                value = intensity[iy, ix]
                color = QColor(MINT if value >= 0 else PURPLE)
                color.setAlpha(int(160 * abs(value)))
                p = point((ix * width / nx, iy * depth / ny))
                painter.fillRect(QRectF(p.x(), p.y(), extent.width() / nx + 0.3, extent.height() / ny + 0.3), color)
        painter.setPen(QColor("#829dac"))
        painter.drawRect(extent)
        painter.setPen(QPen(QColor("#9ea3ae"), 1, Qt.PenStyle.DotLine))
        painter.setBrush(QColor(25, 30, 40, 175))
        for x0, y0, x1, y1 in exclusions:
            painter.drawRect(QRectF(point((x0, y0)), point((x1, y1))))
        for caption, location, color in [("L", left, MINT), ("R", right, MINT),
                                          *((str(i), s, BLUE) for i, s in enumerate(seats, 1))]:
            center = point(location)
            painter.setPen(QColor("#0e1c25"))
            painter.setBrush(QColor(color))
            painter.drawEllipse(center, 9, 9)
            painter.drawText(QRectF(center.x() - 8, center.y() - 8, 16, 16), Qt.AlignmentFlag.AlignCenter, caption)
        if candidate:
            painter.setPen(QPen(QColor(GOLD), 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for location in (candidate.left, candidate.right, candidate.listener):
                painter.drawEllipse(point(location), 10, 10)
        painter.setPen(QColor("#a3b2c1"))
        caption = "Front wall at top · listening height pressure slice"
        if mode:
            caption = f"{mode.frequency:.1f} Hz · positive mint, negative violet · front wall at top"
        painter.drawText(QRectF(0, extent.bottom() + 5, self.width(), 30), Qt.AlignmentFlag.AlignCenter, caption)
