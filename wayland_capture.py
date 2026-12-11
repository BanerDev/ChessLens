
import sys
import time
import struct

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from PySide6.QtMultimedia import (
    QScreenCapture,
    QMediaCaptureSession,
    QVideoSink
)

x, y, width, height = map(int, sys.argv[1:5])

app = QApplication([])

capture = QScreenCapture()
session = QMediaCaptureSession()
sink = QVideoSink()

session.setScreenCapture(capture)
session.setVideoSink(sink)


def receive_frame(frame):
    if not frame.isValid():
        return

    started = time.perf_counter()

    image = frame.toImage()

    if image.isNull():
        return

    if x < 0 or y < 0 or x + width > image.width() or y + height > image.height():
        print("Selected region exceeds shared monitor", file=sys.stderr)
        app.quit()
        return

    image = image.copy(x, y, width, height)

    image = image.scaled(
        512, 512,
        Qt.IgnoreAspectRatio,
        Qt.SmoothTransformation
    )

    image = image.convertToFormat(
        QImage.Format.Format_BGR888
    )

    pixels = image.bits().tobytes()

    duration = (time.perf_counter() - started) * 1000

    try:
        sys.stdout.buffer.write(
            struct.pack("<f", duration) + pixels
        )
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        app.quit()


def capture_error(*args):
    print("Wayland capture error:", args, file=sys.stderr)
    app.quit()


sink.videoFrameChanged.connect(receive_frame)
capture.errorOccurred.connect(capture_error)

QTimer.singleShot(0, lambda: capture.setActive(True))
app.exec()
