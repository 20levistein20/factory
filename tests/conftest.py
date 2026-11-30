import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
for p in (HERE, HERE.parent, HERE.parent / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
