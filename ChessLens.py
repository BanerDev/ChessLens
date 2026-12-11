#!/usr/bin/env python3
"""ChessLens desktop entry point."""
import os
from pathlib import Path
import sys


def main():
    venv = Path(__file__).resolve().parent / ".venv"
    python = venv / "bin" / "python"
    if python.is_file() and Path(sys.prefix).resolve() != venv:
        os.execv(str(python), [str(python), __file__, *sys.argv[1:]])

    if len(sys.argv) in (8, 9) and sys.argv[1] == "--capture-helper":
        from wayland_capture import run
        return run(tuple(map(int, sys.argv[2:8])), screen_review=sys.argv[8:] == ["--screen-review"])

    # XWayland permits placement of the click-through overlay over the selected region.
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    from desktop import run
    return run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
