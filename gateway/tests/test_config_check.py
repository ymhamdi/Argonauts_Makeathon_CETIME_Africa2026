import json

from argogw import config_check
from argogw.outbox import OutboxWorker
from argogw.store import Store
from argosec.siteconfig import CONTRACT_DIR, load_site, site_hash
from gwfakes import FakeAnchor, FakeGraph

VALID = str(CONTRACT_DIR / "site.example.json")
INVALID = str(CONTRACT_DIR / "site.invalid.example.json")


def run(settings, *args, anchor=None, graph=None):
    anchor = anchor or FakeAnchor()
    graph = graph or FakeGraph()
    rc = config_check.main(list(args), settings=settings,
                           worker_factory=lambda st, site, s: OutboxWorker(st, anchor, graph, site))
    return rc, anchor, graph


def test_valid_site_is_hashed_anchored_and_written(settings, capsys):
    rc, anchor, graph = run(settings, VALID)
    out = capsys.readouterr().out
    h = site_hash(load_site(VALID))
    assert rc == 0 and "VALID" in out and h in out and "topic 0.0.4242" in out
    assert json.loads(anchor.messages[0]) == {"v": 1, "type": "config", "kind": "site",
                                              "deployment": "argonauts-makeathon", "sha256": h}
    assert graph.configs[h]["hedera_tx"] and graph.sites == 1


def test_invalid_site_fails_and_anchors_nothing(settings, capsys):
    rc, anchor, graph = run(settings, INVALID)
    out = capsys.readouterr().out
    assert rc == 1 and "INVALID" in out and "chiller_1" in out and ">= 75" in out
    assert anchor.calls == 0 and graph.configs == {}


def test_invalid_pipe_fails(settings, capsys):
    rc, anchor, _ = run(settings, str(CONTRACT_DIR / "site.invalid-pipe.example.json"))
    out = capsys.readouterr().out
    assert rc == 1 and "pipe_13" in out and "carrier mismatch" in out and anchor.calls == 0


def test_hedera_down_queues_for_gateway(settings, capsys):
    rc, anchor, _ = run(settings, VALID, anchor=FakeAnchor(fail=5))
    assert rc == 0 and "queued in outbox" in capsys.readouterr().out
    pending = [r["kind"] for r in Store(settings.db_path).pending_outbox()]
    assert "hedera_config" in pending
