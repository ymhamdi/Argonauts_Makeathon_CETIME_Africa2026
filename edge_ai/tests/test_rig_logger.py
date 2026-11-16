"""C3: fake publisher -> rig_logger (real run(), in-process bus) -> replay, end to end."""

import csv
import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import dry_run  # noqa: E402
import rig_logger  # noqa: E402
from edge_ai.riglog import RigLogger, parse_subject  # noqa: E402

# Real message from the running stack, docs/aas-feed.md (16 Nov)
REAL_VERIFIED = (b'{"v": 1, "kid": "esp32-01", "site": "site1", "machine": "heater_1", "source": "measured", '
                 b'"seq": 21087, "ts": 1794824909346, "body": "{\\"device\\":\\"esp32-01\\",\\"machine\\":\\"heater_1\\",'
                 b'\\"seq\\":21087,\\"ts\\":1794824909346,\\"source\\":\\"measured\\",\\"values\\":{\\"P_heater\\":215.915,'
                 b'\\"duty\\":0.72,\\"cutoff_tripped\\":false}}", "sig": "fZTO", "verified": {"at": 1794824909400, '
                 b'"gateway_version": "0.2.0", "contract_hash": "cc23"}}')


def test_real_verified_message_parsed(tmp_path):
    log = RigLogger(tmp_path, session="s")
    log.handle("argonauts.site1.heater_1.verified", REAL_VERIFIED, rx_unix_ms=1794824909410)
    log.close()
    rows = list(csv.DictReader(open(tmp_path / "s" / "values.csv")))
    got = {r["variable"]: r for r in rows}
    assert set(got) == {"P_heater", "duty", "cutoff_tripped"}
    assert got["P_heater"]["value"] == "215.915" and got["P_heater"]["unit"] == "W"
    assert got["cutoff_tripped"]["value"] == "0"
    assert all(r["verified"] == "1" and r["in_contract"] == "1" and r["ts_ms"] == "1794824909346" for r in rows)
    assert got["duty"]["kid"] == "esp32-01" and got["duty"]["seq"] == "21087"


def test_subjects_are_per_site_no_cross_site_wildcards():
    for s in rig_logger.verified_subjects() + rig_logger.raw_subjects():
        assert not s.startswith("argonauts.*") and ">" not in s
    assert "argonauts.site3.settlement_sim" in rig_logger.verified_subjects()
    assert "argonauts.site1.*.telemetry" in rig_logger.raw_subjects()
    assert parse_subject("argonauts.site2.chiller_1.verified") == ("site2", "chiller_1", "verified")


def test_password_only_from_env(monkeypatch, tmp_path):
    monkeypatch.delenv("NATS_PASS_PLANNER", raising=False)
    with pytest.raises(SystemExit):
        import asyncio
        asyncio.run(rig_logger.run(rig_logger.parse_args(["--url", "nats://x:4222", "--out", str(tmp_path)])))


def test_dry_run_end_to_end(monkeypatch, tmp_path):
    secret = "dry-run-secret-value"
    monkeypatch.setenv("NATS_PASS_PLANNER", secret)
    monkeypatch.setenv("NATS_PASS_DEVWATCH", secret)
    s = dry_run.dry_run(tmp_path, hours=3.0)
    d = Path(s["session_dir"])
    assert s["published"] == s["logged"]  # nothing dropped
    assert s["by_stream"]["verified"] > 0 and s["by_stream"]["raw"] > s["by_stream"]["verified"]  # outage: raw only
    assert s["unknown_machines"] == ["ina226_1"] and "pump_1.vib_rms" in s["unknown_variables"]
    assert max(s["rmse_kf_vs_truth"]) < 0.3
    assert s["windows"] >= 0.99 * 3 * 720  # outage windows replayed from raw rows
    msgs = list(csv.DictReader(open(d / "messages.csv")))
    assert any(m["payload"].startswith("b64:") for m in msgs)  # binary kept
    assert any(m["kind"] == "record" for m in msgs)  # non-telemetry kept raw
    vals = list(csv.DictReader(open(d / "values.csv")))
    assert {r["verified"] for r in vals} == {"0", "1"}
    for f in d.iterdir():
        if f.suffix in (".json", ".csv"):
            assert secret not in f.read_text(errors="ignore")  # no credentials on disk
    assert (d / "replay.png").stat().st_size > 10000


@pytest.mark.skipif(not os.environ.get("NATS_TEST_URL"), reason="live NATS only: set NATS_TEST_URL, NATS_TEST_CA")
def test_live_nats_smoke(tmp_path):
    """On the rig network: connects with the planner user for 15 s and expects verified traffic."""
    import asyncio
    a = rig_logger.parse_args(["--url", os.environ["NATS_TEST_URL"], "--ca", os.environ.get("NATS_TEST_CA", ""),
                               "--out", str(tmp_path), "--duration", "15"])
    log = asyncio.run(rig_logger.run(a))
    assert log.stats.by_stream.get("verified", 0) > 0
