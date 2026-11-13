"""Run the gateway.

    python -m argogw.main            # 15-minute periods
    python -m argogw.main --dev      # 1-minute periods (or ARGONAUTS_DEV=1)
    python -m argogw.main --dev --sim  # + the 3 simulated nodes (security/tools/sim_nodes.py)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path

from .config import Settings
from .service import Gateway, build_backends

SIM_NODES = Path(__file__).resolve().parents[2] / "security" / "tools" / "sim_nodes.py"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev", action="store_true", help="1-minute periods instead of 15")
    ap.add_argument("--sim", action="store_true",
                    help="dev mode only: also run the 3 simulated nodes (no hardware needed)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for noisy in ("neo4j", "hiero_sdk_python", "httpx", "nats"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    s = Settings.from_env(dev=True if a.dev else None)
    if a.sim and not s.dev:
        print("--sim needs dev mode (--dev or ARGONAUTS_DEV=1)", file=sys.stderr)
        return 2
    anchor, graph = build_backends(s)
    gw = Gateway(s, anchor, graph)
    sim = None
    if a.sim:
        sim = subprocess.Popen([sys.executable, str(SIM_NODES)], env={**os.environ, "ARGONAUTS_DEV": "1"})
        logging.getLogger("argogw.main").info("started simulated nodes (pid %s)", sim.pid)
    try:
        asyncio.run(gw.run())
    except KeyboardInterrupt:
        pass
    finally:
        if sim is not None:
            sim.terminate()
            sim.wait(10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
