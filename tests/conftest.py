# GUI tests must never open real windows: force the offscreen platform before
# anything imports PySide6.
import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
