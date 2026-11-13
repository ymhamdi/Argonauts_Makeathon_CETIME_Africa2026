"""Run the gateway.

    python -m argogw.main            # 15-minute periods
    python -m argogw.main --dev      # 1-minute periods (or ARGONAUTS_DEV=1)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .config import Settings
from .service import Gateway, build_backends


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev", action="store_true", help="1-minute periods instead of 15")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for noisy in ("neo4j", "hiero_sdk_python", "httpx", "nats"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    s = Settings.from_env(dev=True if a.dev else None)
    anchor, graph = build_backends(s)
    gw = Gateway(s, anchor, graph)
    try:
        asyncio.run(gw.run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
