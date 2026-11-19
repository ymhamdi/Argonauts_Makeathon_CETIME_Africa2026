"""The seam: contract -> entities covers everything, labels propagate (nothing emulated or simulated is
ever labelled measured), SceneState survives bake -> load unchanged, and colours / SOC equal the
dashboard's own JavaScript."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from argosec.siteconfig import machine_index

from twin3d.render.colors import hsl_params
from twin3d.sources import timeline

REPO = Path(__file__).resolve().parents[2]
CFG = yaml.safe_load((REPO / "twin3d" / "configs" / "scene.yaml").read_text(encoding="utf-8"))


def test_every_machine_and_variable_is_mapped(cm):
    idx = machine_index(cm.dep)
    assert set(cm.entities) == set(idx)
    for m, i in idx.items():
        assert set(cm.entities[m].variables) == set(i["var_specs"])
        assert cm.entities[m].visual


def test_labels(cm):
    for m, e in cm.entities.items():
        for v in e.variables:
            lab = cm.label(m, v)
            if e.source == "simulated":
                assert lab == "simulated"                 # site3 always SIMULÉ
            if v == "Q_cold" and e.source != "simulated":
                assert lab == "emulated"                  # the dashboard's "émulé (loi COP)"
            assert not (lab == "measured" and (e.source == "simulated" or v == "Q_cold"))


def test_bake_load_roundtrip(mpc_hour, tmp_path):
    _, states = mpc_hour
    path = tmp_path / "t.timeline.json.gz"
    timeline.bake(iter(states[:240]), path, {"scenario": "test"})
    meta, back = timeline.load(path)
    assert meta["windows"] == 240
    assert [s.to_json() for s in back] == [json.loads(json.dumps(s.to_json())) for s in states[:240]]
    mid = timeline.sample(back, back[10].t_rel + 2.5)       # halfway between two windows
    assert mid.truth["T_cold"] == pytest.approx((back[10].truth["T_cold"] + back[11].truth["T_cold"]) / 2)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_colors_and_soc_equal_the_dashboard_js():
    temps = [-5, 0, 4, 10, 17.5, 20, 29.9, 30, 41.25, 45, 52.5, 55, 59.99, 60, 75]
    js = f"""
const S = require({json.dumps(str(REPO / 'dashboard' / 'web' / 'store.js'))});
const T = {json.dumps(temps)};
const hot = {{variant: "hot_stratified", params: {{T_in_min: 40}}}}, cold = {{variant: "cold_mixed", params: {{T_in_max: 18, T_min: 5}}}};
console.log(JSON.stringify({{heat: T.map(S.heatColor), cold: T.map(S.coldColor),
  socHot: S.soc(hot, {{T_top: 54, T_upper: 51.5, T_lower: 50.2, T_bot: 49.1}}, {{control: {{T_max_mpc: 55}}}}),
  socCold: S.soc(cold, {{T_cold: 11.7}}, {{}})}}));"""
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    fmt = lambda h: f"hsl({h[0]}, {h[1]}%, {h[2]}%)"
    assert out["heat"] == [fmt(hsl_params(t, CFG["colormaps"]["heat"])) for t in temps]
    assert out["cold"] == [fmt(hsl_params(t, CFG["colormaps"]["cold"])) for t in temps]
    hot_mean = (54 + 51.5 + 50.2 + 49.1) / 4                 # the HUD's SOC: mean of the layers, T_in_min -> T_max_mpc
    assert out["socHot"] == pytest.approx((hot_mean - 40) / (55 - 40))
    assert out["socCold"] == pytest.approx((18 - 11.7) / (18 - 5))
