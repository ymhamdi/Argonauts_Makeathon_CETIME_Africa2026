"""Every scenario's expected outcomes, asserted headless (what `twin3d bench` runs)."""

from pathlib import Path

import pytest

from twin3d import scenarios
from twin3d.sources.inprocess import InProcessRun

NAMES = [p.stem for p in sorted((Path(__file__).resolve().parents[1] / "configs" / "scenarios").glob("*.yaml"))]


@pytest.mark.slow
@pytest.mark.parametrize("name", NAMES)
def test_scenario_assertions(cm, name):
    sc = scenarios.load(name, cm)
    states = list(InProcessRun(cm, sc).run())
    results = scenarios.check(states, sc, cm)
    assert results, f"{name} asserts nothing"
    failed = [(d, detail) for d, ok, detail in results if not ok]
    assert not failed, failed


def test_unknown_site_in_a_scenario_is_refused(cm, tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("id: bad\nhours: 0.1\nevents:\n  - {from_s: 0, to_s: 10, netcut: [site9]}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown measured sites"):
        scenarios.load(str(p), cm)
