#!/usr/bin/env python3
"""ARGONAUTS dashboard: python dashboard/serve.py  ->  http://localhost:8080

Or with the demo: python scripts/demo.py dashboard (start | stop). docs/run.md section 2."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from argodash.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
