"""Qt selector, control window and click-through move overlay."""
import sys

from PySide6.QtCore import QCoreApplication, QPoint, QRect, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QKeySequence, QPainter, QRegion, QShortcut
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox,
    QPushButton, QRubberBand, QVBoxLayout, QWidget,
)

from capture import CaptureWorker
from game_review import GameReview, MAX_PGN_BYTES, ReviewSelection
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


def supported_screen():
    screens = QApplication.screens()
    if len(screens) == 1 and screens[0].devicePixelRatio() == 1:
        return screens[0]
    return None


def saved_region(settings, screen):
    if screen is None or settings.value("capture/screen") != screen.name():
        return None
    if settings.value("capture/size") != screen.size():
        return None
    region = settings.value("capture/region")
    if not isinstance(region, QRect) or not region.isValid() or min(region.width(), region.height()) <= 20:
        return None
    region = region.translated(screen.geometry().topLeft())
    return region if screen.geometry().contains(region) else None


class ChessLens(QWidget):
    def __init__(self, *, settings=None):
        super().__init__()
        self.settings = settings if settings is not None else QSettings("ChessLens", "ChessLens")
        self.saved_selection = saved_region(self.settings, supported_screen())
        self.selection = None
        self.selection_screen = None
        self.selection_needs_save = False
        self.overlay = None
        self.aligned = False
        self.opening_status = None
        self.review = None
        self.opening_dialog = None
        self.declined_opening = None
        self.selector = None
        self.worker = None
        self.enabled = False
        self.reselecting = False
        self.closing = False
        self.setWindowTitle("ChessLens")
        self.setMinimumWidth(320)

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
        self.shortcut_status = QLabel("Registering Ctrl+Alt+A…")
        self.shortcut_status.setObjectName("subtle")

        for label in (title, self.status, self.details, self.analysis_status):
            label.setWordWrap(True)
            layout.addWidget(label)
        controls = QHBoxLayout()
        controls.addWidget(self.select_button)
        controls.addWidget(self.analysis_button)
        layout.addLayout(controls)
        layout.addWidget(self.shortcut_status)
        self.set_controls(False)
        self.open_review_shortcut = QShortcut(QKeySequence.StandardKey.Open, self)
        self.open_review_shortcut.activated.connect(self.open_review)
        self.leave_review_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.leave_review_shortcut.activated.connect(self.leave_review)
        self.analysis_button.setToolTip("Ctrl+Alt+A to toggle analysis. Ctrl+O to open a completed game PGN.")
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
            self.set_controls(supported_screen() is not None)
            self.status.setText("Start Analysis to scan the monitor")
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
        self.analysis_button.setEnabled(active)

    def open_review(self):
        if self.closing or self.selector is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "Open a completed game", "", "Chess games (*.pgn)")
        if not filename:
            return
        try:
            with open(filename, "rb") as file:
                data = file.read(MAX_PGN_BYTES + 1)
            if len(data) > MAX_PGN_BYTES:
                raise ValueError("Choose a single-game PGN smaller than 1 MB.")
            game = GameReview(data.decode("utf-8-sig"))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "PGN unavailable", str(error))
            return

        options = ["Match the visible board automatically", *game.labels]
        option, accepted = QInputDialog.getItem(
            self, "Review position", "Choose a PGN position or match the board", options, 0, False
        )
        if accepted:
            index = options.index(option)
            self.set_review(ReviewSelection(game, index - 1 if index else None))

    def leave_review(self):
        if self.review is not None:
            self.set_review(None)

    def set_review(self, selection):
        self.stop_analysis()
        self.review = selection
        if self.worker is not None:
            self.worker.set_review(selection)
        if selection is None:
            self.details.setText("Practice · show the starting position")
        else:
            self.details.setText("Review · show the PGN position and choose Start Analysis")

    def restore_capture(self):
        if self.worker is None and self.selector is None and not self.closing:
            self.saved_selection = saved_region(self.settings, supported_screen())
            self.start_capture(self.saved_selection)

    def select_region(self):
        if self.worker is not None:
            self.reselecting = True
            self.set_controls(False)
            self.select_button.setEnabled(False)
            self.stop_analysis()
            self.worker.requestInterruption()
            return

        screen = supported_screen()
        if screen is None:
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
            if self.saved_selection is not None:
                self.restore_capture()
            else:
                self.status.setText("Select the board to begin")
            return
        self.start_capture(region, save=True)

    def start_capture(self, region, *, save=False, screen_review=False):
        screen = supported_screen()
        if region is None or screen is None or not screen.geometry().contains(region):
            self.status.setText("Select the board on the current monitor")
            self.set_controls(False)
            return
        self.selection = QRect(region)
        self.selection_screen = screen
        self.selection_needs_save = save
        screen = screen.geometry()
        if screen_review:
            self.move(screen.topLeft())
        elif self.frameGeometry().intersects(region):
            for point in (screen.topLeft(), QPoint(region.right() + 16, screen.top()),
                          QPoint(screen.left(), region.bottom() + 16), screen.bottomRight() - self.rect().bottomRight()):
                candidate = self.frameGeometry()
                candidate.moveTopLeft(point)
                if screen.contains(candidate) and not candidate.intersects(region):
                    self.move(point)
                    break
        self.overlay = Overlay(region)
        self.status.setText("Full-monitor screen review" if screen_review else
                            f"Selected board · {region.width()} × {region.height()}")
        self.worker = CaptureWorker((*region.translated(-screen.topLeft()).getRect(),
                                     screen.width(), screen.height()), screen_review=screen_review)
        self.overlay.move_changed.connect(self.worker.set_overlay_move)
        self.worker.report.connect(self.capture_report)
        self.worker.board_report.connect(self.board_report)
        self.worker.board_bounds.connect(self.align_overlay)
        self.worker.engine_report.connect(self.engine_report)
        self.worker.capture_ended.connect(self.capture_ended)
        self.worker.finished.connect(self.capture_finished)
        self.worker.set_review(self.review)
        self.worker.set_analysis_enabled(self.enabled)
        self.worker.start()
        self.set_controls(True)

    def align_overlay(self, bounds):
        if self.sender() is not self.worker or self.overlay is None:
            return
        self.aligned = bounds is not None
        self.overlay.set_move(None)
        if self.aligned:
            screen = self.selection_screen
            self.overlay.setGeometry(QRect(*bounds).translated(screen.geometry().topLeft()))
            if self.selection_needs_save:
                self.settings.setValue("capture/screen", screen.name())
                self.settings.setValue("capture/size", screen.size())
                self.settings.setValue("capture/region", self.selection.translated(-screen.geometry().topLeft()))
                self.settings.sync()
                self.saved_selection = QRect(self.selection)
                self.selection_needs_save = False

    def capture_report(self, message):
        if self.sender() is self.worker:
            self.status.setText(message)

    def board_report(self, result, black, unknown):
        if self.sender() is not self.worker:
            return
        if self.overlay is not None:
            if black is not None:
                self.overlay.set_orientation(black)
            if result.game_over:
                self.overlay.set_move(None)
        if result.fen:
            self.declined_opening = None
        side = "" if black is None or self.review else ("Black · " if black else "White · ")
        suffix = f" · {unknown} uncertain" if unknown else ""
        self.details.setText(side + result.message + suffix)
        self.details.setToolTip(result.fen or result.message)
        self.opening_status = result if result.opening_move else None
        if self.opening_dialog is not None and self.opening_status is None:
            self.opening_dialog.reject()
        self.ask_opening_confirmation()

    def ask_opening_confirmation(self):
        status = self.opening_status
        worker = self.worker
        if (status is None or worker is None or not self.enabled or self.opening_dialog is not None
                or status.opening_move == self.declined_opening):
            return
        dialog = QMessageBox(self)
        self.opening_dialog = dialog
        dialog.setWindowTitle("Verify the opening move")
        dialog.setText(status.message + ".")
        dialog.setInformativeText("Check the practice board’s move list before confirming.")
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)

        def completed(answer):
            self.opening_dialog = None
            if answer == QMessageBox.StandardButton.Yes and worker is self.worker:
                worker.confirm_opening(status.opening_move)
            else:
                self.declined_opening = status.opening_move
            dialog.deleteLater()

        dialog.finished.connect(completed)
        dialog.open()

    def engine_report(self, result):
        if (self.sender() is self.worker and self.enabled
                and self.worker.result_is_current(result)):
            self.analysis_status.setText(result.text)
            if self.overlay is not None:
                self.overlay.set_move(result.move if self.aligned else None)

    def toggle_analysis(self):
        if self.closing or self.reselecting or self.selector is not None:
            return
        if self.worker is None:
            screen = supported_screen()
            if screen is not None:
                self.start_capture(screen.geometry(), screen_review=True)
        if self.worker is None or not self.worker.isRunning():
            return
        if self.enabled:
            self.stop_analysis()
        else:
            self.enabled = True
            self.worker.set_analysis_enabled(True)
            self.analysis_button.setText("Stop Analysis")
            if self.worker.screen_review:
                self.analysis_status.setText("Waiting for a verified screen review position")
                self.showMinimized()
            else:
                self.analysis_status.setText("Waiting for a verified PGN position" if self.review is not None
                                             else "Waiting for a verified position on your turn")
            self.declined_opening = None
            self.ask_opening_confirmation()

    def stop_analysis(self):
        self.enabled = False
        if self.opening_dialog is not None:
            self.opening_dialog.reject()
        if self.worker is not None:
            self.worker.set_analysis_enabled(False)
            if self.worker.screen_review and self.isMinimized() and not self.closing:
                self.showNormal()
        if self.overlay is not None:
            self.overlay.set_move(None)
        self.analysis_button.setText("Start Analysis")
        self.analysis_status.setText("Analysis paused")

    def capture_ended(self):
        if self.sender() is self.worker:
            self.stop_analysis()
            self.set_controls(False)

    def capture_finished(self):
        if self.sender() is not self.worker:
            return
        self.stop_analysis()
        self.worker.deleteLater()
        self.worker = None
        self.aligned = False
        self.opening_status = None
        self.declined_opening = None
        if self.overlay is not None:
            self.overlay.close()
            self.overlay.deleteLater()
            self.overlay = None
        self.set_controls(supported_screen() is not None)
        self.details.setText("No shared board")
        if not self.reselecting and not self.closing:
            self.status.setText("Use Start Analysis to scan the monitor again")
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

    import cv2

    # Board-sized operations are faster without OpenCV's desktop-sized pool.
    cv2.setNumThreads(1)
    app = QApplication(argv)
    app.setApplicationName("ChessLens")
    app.setDesktopFileName(APPLICATION_ID)
    app.setQuitOnLastWindowClosed(False)
    window = ChessLens()
    window.show()
    return app.exec()
