import sys
from pathlib import Path

# make keytool.py / verify.py importable as modules
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
