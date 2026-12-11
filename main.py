
import sys
from capture import CaptureWorker

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QColor, QPainter, QPen, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QPushButton,
    QVBoxLayout,
    QRubberBand,
    QLabel,
)


class Overlay(QWidget):
    def __init__(self, region):
        super().__init__()

        self.move = None

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus
            | Qt.X11BypassWindowManagerHint
        )

        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setGeometry(region)
        self.update_mask()

    def square_rect(self, square):
        col = ord(square[0]) - ord("a")
        row = 8 - int(square[1])

        left = round(col * self.width() / 8)
        right = round((col + 1) * self.width() / 8)
        top = round(row * self.height() / 8)
        bottom = round((row + 1) * self.height() / 8)

        return QRect(
            left, top,
            right - left,
            bottom - top
        )

    def ring(self, rect, thickness):
        from PySide6.QtGui import QRegion

        outer = QRegion(rect)
        inner = QRegion(
            rect.adjusted(
                thickness, thickness,
                -thickness, -thickness
            )
        )

        return outer.subtracted(inner)

    def highlight_regions(self):
        regions = [
            (self.ring(self.rect(), 3), QColor("#00ff88"))
        ]

        if self.move:
            thickness = max(
                2, int(min(self.width(), self.height()) * 2.5 / 512)
            )

            regions.append((
                self.ring(
                    self.square_rect(self.move[:2]),
                    thickness
                ),
                QColor("#00e5ff")
            ))

            regions.append((
                self.ring(
                    self.square_rect(self.move[2:4]),
                    thickness
                ),
                QColor("#00ff88")
            ))

        return regions

    def update_mask(self):
        from PySide6.QtGui import QRegion

        mask = QRegion()

        for region, color in self.highlight_regions():
            mask = mask.united(region)

        self.setMask(mask)

    def set_move(self, move):
        if self.move == move:
            return

        self.move = move
        self.update_mask()
        self.update()

    def resizeEvent(self, event):
        self.update_mask()
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)

        for region, color in self.highlight_regions():
            painter.setClipRegion(region)
            painter.fillRect(self.rect(), color)




class Selector(QWidget):
    def __init__(self, callback):
        super().__init__()

        self.callback = callback
        self.origin = None

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )

        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)

        screen = QApplication.screenAt(QCursor.pos())
        self.setGeometry(screen.geometry())

        self.rubber_band = QRubberBand(
            QRubberBand.Shape.Rectangle, self
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 100))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.origin = event.position().toPoint()
            self.global_origin = event.globalPosition().toPoint()
            self.rubber_band.setGeometry(
                QRect(self.origin, self.origin)
            )
            self.rubber_band.show()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.rubber_band.setGeometry(
                QRect(
                    self.origin,
                    event.position().toPoint()
                ).normalized()
            )

    def mouseReleaseEvent(self, event):
        if self.origin is None:
            return

        region = QRect(self.global_origin, event.globalPosition().toPoint()).normalized()

        self.close()

        if region.width() > 20 and region.height() > 20:
            self.callback(region)
        else:
            self.callback(None)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
            self.callback(None)


class ChessLens(QWidget):
    def __init__(self):
        super().__init__()

        self.overlay = None
        self.selector = None
        self.capture_worker = None

        self.setWindowTitle("ChessLens")
        self.resize(320, 200)

        layout = QVBoxLayout(self)

        self.status = QLabel("No region selected")
        self.capture_status = QLabel("Capture inactive")

        select_button = QPushButton("Select region")
        select_button.clicked.connect(self.select_region)

        toggle_button = QPushButton("Toggle overlay")
        toggle_button.clicked.connect(self.toggle_overlay)

        exit_button = QPushButton("Exit")
        exit_button.clicked.connect(QApplication.quit)

        layout.addWidget(self.status)
        layout.addWidget(self.capture_status)

        self.recognition_status = QLabel("Not calibrated")
        self.recognition_status.setWordWrap(True)
        layout.addWidget(self.recognition_status)

        calibration_button = QPushButton("Calibrate board")
        calibration_button.clicked.connect(self.calibrate)
        layout.addWidget(calibration_button)

        from PySide6.QtWidgets import QCheckBox

        self.practice_mode = QCheckBox("Enable practice analysis")
        self.practice_mode.toggled.connect(self.clear_highlights)
        self.practice_mode.toggled.connect(
            lambda enabled: self.capture_worker.set_analysis_enabled(enabled)
            if self.capture_worker else None
        )

        self.analysis_status = QLabel("Practice analysis disabled")
        self.analysis_status.setWordWrap(True)
        self.analysis_status.setMinimumHeight(85)

        layout.addWidget(self.practice_mode)
        layout.addWidget(self.analysis_status)
        layout.addWidget(select_button)
        layout.addWidget(toggle_button)
        layout.addWidget(exit_button)

    def select_region(self):
        self.stop_capture()
        if self.overlay:
            self.overlay.close()
            self.overlay = None

        self.hide()

        self.selector = Selector(self.create_overlay)
        self.selector.show()
        self.selector.activateWindow()

    def create_overlay(self, region):
        if region is not None:
            self.overlay = Overlay(region)
            self.show()
            self.overlay.show()
            self.overlay.setGeometry(region)
            self.overlay.raise_()
            self.start_capture()

            self.status.setText(
                f"Region: {region.width()} x {region.height()}"
            )
        else:
            self.status.setText("No region selected")

        self.show()

    def toggle_overlay(self):
        if self.overlay:
            visible = not self.overlay.isVisible()
            self.overlay.setVisible(visible)

            if visible:
                self.overlay.raise_()
                self.start_capture()
            else:
                self.stop_capture()

    def calibrate(self):
        if self.capture_worker and self.capture_worker.isRunning():
            self.recognition_status.setText("Calibrating...")
            self.capture_worker.calibration_requested.set()
        else:
            self.recognition_status.setText("Select a board first")

    def handle_engine_report(self, message):
        import chess

        if self.sender() is not self.capture_worker:
            return

        self.analysis_status.setText(message)
        move = None

        if self.practice_mode.isChecked() and message.startswith("Best move:"):
            try:
                first_line = message.splitlines()[0]
                uci = first_line.rsplit("(", 1)[1].rstrip(")")
                parsed = chess.Move.from_uci(uci)

                if parsed:
                    move = parsed.uci()

            except (ValueError, IndexError):
                pass

        if self.overlay:
            self.overlay.set_move(move)
            print("Overlay move:", move, flush=True)

    def clear_highlights(self, enabled):
        if not enabled and self.overlay:
            self.overlay.set_move(None)

    def start_capture(self):
        self.stop_capture()

        region = self.overlay.geometry()
        screen = QApplication.screenAt(region.center())

        if screen is None or screen.devicePixelRatio() != 1:
            self.capture_status.setText("Capture requires 100% display scaling")
            return

        self.capture_worker = CaptureWorker(region.getRect())
        self.capture_worker.report.connect(self.capture_status.setText)
        self.capture_worker.board_report.connect(
            self.recognition_status.setText
        )
        self.capture_worker.engine_report.connect(
            self.handle_engine_report
        )

        self.capture_worker.set_analysis_enabled(
            self.practice_mode.isChecked()
        )

        self.capture_worker.start()

    def stop_capture(self):
        if self.capture_worker:
            self.capture_worker.requestInterruption()
            self.capture_worker.wait()
            self.capture_worker = None

        self.capture_status.setText("Capture inactive")
        self.practice_mode.setChecked(False)
        self.analysis_status.setText("Practice analysis disabled")


app = QApplication(sys.argv)
app.setQuitOnLastWindowClosed(False)

window = ChessLens()
window.setMinimumSize(460, 490)
window.recognition_status.setMinimumHeight(100)
app.aboutToQuit.connect(window.stop_capture)
window.show()

sys.exit(app.exec())
