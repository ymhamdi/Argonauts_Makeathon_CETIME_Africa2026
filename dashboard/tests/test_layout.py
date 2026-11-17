"""Layout check of the overview (and of "Détail par site", where the dense site cards live)
with Playwright, on the running dashboard with live data: 1920x1080 and 1600x900, light and
dark. Fails on clipped text, overlapping panels / titles / map labels, text under 14 px, key
numbers under 28 px, an overview that does not fit the window, a unit not glued with a
non-breaking space, or a code identifier visible on the overview (dashboard/tools/layoutcheck.py).

Needs the stack and the simulated boards (python scripts/demo.py start ... then sim); skipped
otherwise. ARGO_DASH_URL overrides http://localhost:8080.
"""
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import layoutcheck  # noqa: E402

URL = os.environ.get("ARGO_DASH_URL", "http://localhost:8080")


@pytest.fixture(scope="module")
def report():
    ok, why = layoutcheck.live(URL)
    if not ok:
        pytest.skip(why)
    return layoutcheck.run(URL, screens=("vue", "site"), wait_s=5)


@pytest.mark.parametrize("theme", layoutcheck.THEMES)
@pytest.mark.parametrize("size", [f"{w}x{h}" for w, h in layoutcheck.SIZES])
@pytest.mark.parametrize("screen", ["vue", "site"])
def test_layout(report, screen, size, theme):
    probs = report[f"{screen} {theme} {size}"]
    assert not probs, "\n".join(probs[:30])
