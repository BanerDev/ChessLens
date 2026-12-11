"""Qt selector, control window and click-through move overlay."""
import sys

from PySide6.QtCore import QCoreApplication, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QRegion
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton, QRubberBand, QVBoxLayout, QWidget,
)

from capture import CaptureWorker
from recognition import OVERLAY_ALPHA, OVERLAY_BGR, screen_square
from shortcuts import APPLICATION_ID, GlobalShortcut, SOCKET_NAME


def square_rect(square, width, height, *, black=False):
    row, column = screen_square(square, black)
    left, right = round(column * width / 8), round((column + 1) * width / 8)
    top, bottom = round(row * height / 8), round((row + 1) * height / 8)
    return QRect(left, top, right - left, bottom - top)


class Overlay(QWidget):
    move_changed = Signal(object, bool)

    def __init__(self, region):
        super().__init__()
        self.move = None
        self.black = False
        self.highlights = []
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
            | Qt.X11BypassWindowManagerHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setGeometry(region)
        self.refresh()

    def set_orientation(self, black):
        if self.black != black:
            self.black = black
            self.set_move(None)

    def refresh(self):
        self.highlights = []
        if self.move:
            for square, (blue, green, red) in zip((self.move[:2], self.move[2:4]), OVERLAY_BGR):
                rect = square_rect(square, self.width(), self.height(), black=self.black)
                self.highlights.append((rect, QColor(red, green, blue, OVERLAY_ALPHA)))
        if self.highlights:
            self.setMask(QRegion(self.highlights[0][0]).united(QRegion(self.highlights[1][0])))
            self.show()
        else:
            self.hide()
        self.update()

    def set_move(self, move):
        if move != self.move:
            self.move = move
            self.move_changed.emit(move, self.black)
            self.refresh()

    def resizeEvent(self, event):
        self.refresh()
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.fillRect(event.rect(), Qt.transparent)
        for rect, colour in self.highlights:
            painter.fillRect(rect, colour)
        painter.end()


class Selector(QWidget):
    def __init__(self, screen, callback):
        super().__init__()
        self.callback = callback
        self.origin = None
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        self.setGeometry(screen.geometry())
        self.rubber_band = QRubberBand(QRubberBand.Shape.Rectangle, self)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 100))
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.origin = event.position().toPoint()
            self.rubber_band.setGeometry(QRect(self.origin, self.origin))
            self.rubber_band.show()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            point = event.position().toPoint()
            self.rubber_band.setGeometry(QRect(self.origin, point).normalized())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.origin is not None:
            point = event.position().toPoint()
            local = QRect(self.origin, point).normalized().intersected(self.rect())
            board = local.translated(self.geometry().topLeft())
            self.finish(board if board.width() > 20 and board.height() > 20 else None)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.finish(None)
        else:
            super().keyPressEvent(event)

    def finish(self, region):
        self.close()
        self.callback(region)


class ChessLens(QWidget):
    def __init__(self):
        super().__init__()
        self.overlay = None
        self.selector = None
        self.worker = None
        self.enabled = False
        self.reselecting = False
        self.closing = False
        self.setWindowTitle("ChessLens")
        self.setMinimumWidth(350)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(9)
        title = QLabel("ChessLens")
        title.setObjectName("title")
        self.status = QLabel("Select the board to begin")
        self.status.setObjectName("subtle")
        self.details = QLabel("No shared board")
        self.details.setObjectName("details")
        self.analysis_status = QLabel("Analysis paused")
        self.analysis_status.setObjectName("analysis")

        self.select_button = QPushButton("Select Region")
        self.select_button.clicked.connect(self.select_region)
        self.analysis_button = QPushButton("Start Analysis")
        self.analysis_button.setObjectName("primary")
        self.analysis_button.clicked.connect(self.toggle_analysis)
        self.calibrate_button = QPushButton("Calibrate")
        self.calibrate_button.setToolTip("Use the standard starting position with the full board in the selected region")
        self.calibrate_button.clicked.connect(lambda: self.reset_position(calibrate=True))
        self.reset_button = QPushButton("New Game")
        self.reset_button.setToolTip("Reset tracking when the visible board is in the standard starting position")
        self.reset_button.clicked.connect(self.reset_position)
        self.shortcut_status = QLabel("Registering Ctrl+Alt+A…")
        self.shortcut_status.setObjectName("subtle")

        for label in (title, self.status, self.details, self.analysis_status):
            label.setWordWrap(True)
            layout.addWidget(label)
        for buttons in ((self.select_button, self.analysis_button), (self.calibrate_button, self.reset_button)):
            row = QHBoxLayout()
            for button in buttons:
                row.addWidget(button)
            layout.addLayout(row)
        layout.addWidget(self.shortcut_status)
        self.set_controls(False)
        self.setStyleSheet("""
            QWidget { background: #111012; color: #f1e9ea; font-size: 13px; }
            QLabel#title { color: #f7f0f0; font-size: 26px; font-weight: 700; }
            QLabel#subtle { color: #b7a5aa; font-size: 11px; }
            QLabel#analysis {
                color: #ffd4d7; background: #201418; border: 1px solid #4b2831;
                border-radius: 6px; padding: 10px;
            }
            QPushButton {
                background: #21191c; border: 1px solid #47343a; border-radius: 5px;
                padding: 7px 10px; font-weight: 600;
            }
            QPushButton#primary { background: #761f31; border-color: #aa4054; }
            QPushButton:hover { border-color: #d16b7d; }
            QPushButton:disabled { color: #8c7d82; background: #191518; border-color: #34292d; }
        """)

        self.hotkey = GlobalShortcut(self)
        self.hotkey.activated.connect(self.toggle_analysis)
        self.hotkey.status.connect(self.shortcut_status.setText)
        self.command_server = QLocalServer(self)
        self.command_server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if self.command_server.listen(SOCKET_NAME):
            self.command_server.newConnection.connect(self.handle_local_connection)
            self.hotkey.start()
        else:
            self.shortcut_status.setText("Shortcut is managed by the existing ChessLens instance")

    def handle_local_connection(self):
        while self.command_server.hasPendingConnections():
            socket = self.command_server.nextPendingConnection()

            def read_command(connection=socket):
                if not connection.canReadLine():
                    return
                if bytes(connection.readLine(64)).strip() == b"toggle":
                    self.toggle_analysis()
                connection.disconnectFromServer()

            socket.readyRead.connect(read_command)
            socket.disconnected.connect(socket.deleteLater)
            QTimer.singleShot(1500, socket, socket.disconnectFromServer)
            read_command()

    def set_controls(self, active):
        for button in (self.analysis_button, self.calibrate_button, self.reset_button):
            button.setEnabled(active)

    def select_region(self):
        if self.worker is not None:
            self.reselecting = True
            self.set_controls(False)
            self.select_button.setEnabled(False)
            self.stop_analysis()
            self.worker.requestInterruption()
            return

        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if len(QApplication.screens()) != 1 or screen.devicePixelRatio() != 1:
            self.status.setText("Board capture requires one monitor at 100% scaling")
            return
        self.select_button.setEnabled(True)
        self.hide()
        self.selector = Selector(screen, self.create_overlay)
        self.selector.show()
        self.selector.activateWindow()

    def create_overlay(self, region):
        self.selector.deleteLater()
        self.selector = None
        self.show()
        if region is None:
            self.status.setText("Select the board to begin")
            return

        screen = QApplication.primaryScreen().geometry()
        if self.frameGeometry().intersects(region):
            for point in (screen.topLeft(), QPoint(region.right() + 16, screen.top()),
                          QPoint(screen.left(), region.bottom() + 16), screen.bottomRight() - self.rect().bottomRight()):
                candidate = self.frameGeometry()
                candidate.moveTopLeft(point)
                if screen.contains(candidate) and not candidate.intersects(region):
                    self.move(point)
                    break
        self.overlay = Overlay(region)
        self.status.setText(f"Selected board · {region.width()} × {region.height()}")
        self.worker = CaptureWorker(region.translated(-screen.topLeft()).getRect())
        self.overlay.move_changed.connect(self.worker.set_overlay_move)
        self.worker.report.connect(self.capture_report)
        self.worker.board_report.connect(self.board_report)
        self.worker.engine_report.connect(self.engine_report)
        self.worker.finished.connect(self.capture_finished)
        self.worker.start()
        self.set_controls(True)

    def capture_report(self, message):
        if self.sender() is self.worker:
            self.status.setText(message)

    def board_report(self, result, black, unknown):
        if self.sender() is not self.worker:
            return
        if self.overlay is not None:
            if black is not None:
                self.overlay.set_orientation(black)
            if not result.fen:
                self.overlay.set_move(None)
        side = "" if black is None else ("Black · " if black else "White · ")
        suffix = f" · {unknown} uncertain" if unknown else ""
        self.details.setText(side + result.message + suffix)
        self.details.setToolTip(result.fen or result.message)

    def engine_report(self, result):
        if (self.sender() is self.worker and self.enabled
                and self.worker.result_is_current(result)):
            self.analysis_status.setText(result.text)
            if self.overlay is not None:
                self.overlay.set_move(result.move)

    def reset_position(self, *, calibrate=False):
        if self.worker is None:
            return
        self.worker.reset_position(calibrate=calibrate)
        if self.overlay is not None:
            self.overlay.set_move(None)
        self.details.setText("Calibrating…" if calibrate else "Waiting for the starting board")
        if self.enabled:
            self.analysis_status.setText("Waiting for a verified position on your turn")

    def toggle_analysis(self):
        if self.closing or self.reselecting or self.worker is None or not self.worker.isRunning():
            return
        if self.enabled:
            self.stop_analysis()
        else:
            self.enabled = True
            self.worker.set_analysis_enabled(True)
            self.analysis_button.setText("Stop Analysis")
            self.analysis_status.setText("Waiting for a verified position on your turn")

    def stop_analysis(self):
        self.enabled = False
        if self.worker is not None:
            self.worker.set_analysis_enabled(False)
        if self.overlay is not None:
            self.overlay.set_move(None)
        self.analysis_button.setText("Start Analysis")
        self.analysis_status.setText("Analysis paused")

    def capture_finished(self):
        if self.sender() is not self.worker:
            return
        self.stop_analysis()
        self.worker.deleteLater()
        self.worker = None
        if self.overlay is not None:
            self.overlay.close()
            self.overlay.deleteLater()
            self.overlay = None
        self.set_controls(False)
        self.details.setText("No shared board")
        if self.reselecting and not self.closing:
            self.reselecting = False
            self.select_region()

    def closeEvent(self, event):
        self.closing = True
        self.stop_analysis()
        self.hotkey.requestInterruption()
        if self.worker is not None:
            self.worker.requestInterruption()
        if self.worker is not None or self.hotkey.isRunning():
            event.ignore()
            self.hide()
            QTimer.singleShot(50, self, self.close)
            return
        self.command_server.close()
        event.accept()
        QApplication.quit()


def run(argv):
    if "--toggle" in argv:
        app = QCoreApplication([])
        socket = QLocalSocket()
        socket.connectToServer(SOCKET_NAME)
        if not socket.waitForConnected(800):
            print("ChessLens is not running", file=sys.stderr)
            return 1
        socket.write(b"toggle\n")
        socket.flush()
        if socket.bytesToWrite():
            socket.waitForBytesWritten(800)
        socket.disconnectFromServer()
        return 0

    app = QApplication(argv)
    app.setApplicationName("ChessLens")
    app.setDesktopFileName(APPLICATION_ID)
    app.setQuitOnLastWindowClosed(False)
    window = ChessLens()
    window.show()
    return app.exec()
