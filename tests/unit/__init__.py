# Make ``src/`` importable for ``python -m unittest discover -s tests/unit -t .``
# (pytest uses ``pythonpath = ["src"]`` from pyproject.toml).
import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
