"""Replay a logged session through ThreeStageState and plot it.

    python tools/replay_log.py logs/<session> [--source prefer_verified|verified|raw] [--layers 3]

Writes <session>/replay.png and <session>/replay_summary.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edge_ai.config import make_site  # noqa: E402
from edge_ai.replay import load_windows, plot_replay, replay, summary  # noqa: E402


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("session", help="session directory written by tools/rig_logger.py")
    ap.add_argument("--source", default="prefer_verified", choices=("prefer_verified", "verified", "raw"))
    ap.add_argument("--layers", type=int, default=3, help="hot-tank layers (3 = contract v3)")
    a = ap.parse_args(argv)
    d = Path(a.session)
    site = make_site(a.layers)
    rec = replay(load_windows(d / "values.csv", a.source), site)
    s = summary(rec)
    (d / "replay_summary.json").write_text(json.dumps(s, indent=1))
    plot_replay(rec, d / "replay.png", title=f"Replay {d.name} (source: {a.source})")
    print(json.dumps(s, indent=1))
    print("wrote", d / "replay.png")
    return s


if __name__ == "__main__":
    main()
