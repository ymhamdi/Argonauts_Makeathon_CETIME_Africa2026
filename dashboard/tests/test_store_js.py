"""Runs the browser data helpers' tests (dashboard/tests/store.test.js) with node, if installed."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_store_js():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    r = subprocess.run([node, "--test", str(Path(__file__).with_name("store.test.js"))], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
