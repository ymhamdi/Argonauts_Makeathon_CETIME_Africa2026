#!/usr/bin/env python3
"""Independent audit: recompute Merkle roots from the raw signed readings and compare
them with the roots anchored on Hedera (mirror node REST API).

    python security/verify.py --machine heater_1 --from 2026-11-13T10:00 --to 2026-11-13T12:00
    python security/verify.py                      # every anchored batch
    python security/verify.py --tamper-demo        # edit one value in a COPY of the DB -> TAMPERED
    python security/verify.py --keys               # devices.json == key registry on Hedera?

Trusted inputs: the signed raw bodies, security/devices.json, site.json, the Hedera
topic id from infra/.env, and Hedera itself. Roots, topic ids and records stored in
the gateway DB are NOT trusted (only used to explain what changed).

Exit codes: 0 UNTOUCHED, 2 TAMPERED, 3 nothing anchored yet, 4 Hedera unreachable.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
from nacl.exceptions import BadSignatureError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from argosec.envfile import load_env, repo_path  # noqa: E402
from argosec.keys import Keyring  # noqa: E402
from argosec.merkle import merkle_proof, merkle_root, verify_proof  # noqa: E402
from argosec.records import period_start, rebuild_period, record_bytes, record_leaf  # noqa: E402
from argosec.records import NotRealDataError  # noqa: E402
from argosec.settlement import build_settlement, settlement_hash  # noqa: E402
from argosec.siteconfig import DEFAULT_MARGIN_PCT, load_site, machine_index, pipes  # noqa: E402

Fetch = Callable[[str, int], dict]
ListFetch = Callable[[str], list]


class HederaUnavailable(Exception):
    pass


# --------------------------------------------------------------------------- Hedera
def mirror_fetcher(mirror_url: str, timeout: float = 10.0) -> Fetch:
    def fetch(topic: str, seq: int) -> dict:
        url = f"{mirror_url.rstrip('/')}/api/v1/topics/{topic}/messages/{seq}"
        try:
            r = httpx.get(url, timeout=timeout)
        except httpx.HTTPError as e:
            raise HederaUnavailable(f"mirror node unreachable: {type(e).__name__}") from None
        if r.status_code == 404:
            return {}
        if r.status_code != 200:
            raise HederaUnavailable(f"mirror node HTTP {r.status_code}")
        j = r.json()
        msg = json.loads(base64.b64decode(j["message"]))
        msg["_consensus_timestamp"] = j.get("consensus_timestamp")
        return msg
    return fetch


def mirror_list_fetcher(mirror_url: str, timeout: float = 10.0) -> ListFetch:
    """All JSON messages of a topic, in consensus order (follows mirror-node paging)."""
    base = mirror_url.rstrip("/")

    def fetch_all(topic: str) -> list[dict]:
        url: str | None = f"{base}/api/v1/topics/{topic}/messages?order=asc&limit=100"
        out = []
        while url:
            try:
                r = httpx.get(url, timeout=timeout)
            except httpx.HTTPError as e:
                raise HederaUnavailable(f"mirror node unreachable: {type(e).__name__}") from None
            if r.status_code != 200:
                raise HederaUnavailable(f"mirror node HTTP {r.status_code}")
            j = r.json()
            for m in j.get("messages", []):
                try:
                    msg = json.loads(base64.b64decode(m["message"]))
                except (ValueError, KeyError, TypeError):
                    continue  # not one of ours
                if isinstance(msg, dict):
                    msg["_seq"] = m.get("sequence_number")
                    msg["_consensus_timestamp"] = m.get("consensus_timestamp")
                    out.append(msg)
            nxt = (j.get("links") or {}).get("next")
            url = f"{base}{nxt}" if nxt else None
        return out
    return fetch_all


def verify_keys(devices_path: Path, dep: dict, topic: str, list_fetch: ListFetch) -> int:
    """--keys: every active device's key must be the latest one registered on Hedera."""
    from argosec.registry import check_registry, registry_entries

    entries = registry_entries(devices_path, dep)
    msgs = list_fetch(topic)
    when = {m["kid"]: (m.get("_seq"), m.get("_consensus_timestamp")) for m in msgs
            if m.get("type") == "config" and m.get("kind") == "key"}
    res = check_registry(entries, msgs)
    print(f"key registry on topic {topic} ({len(msgs)} messages)")
    for e in entries:
        st = res[e["kid"]]
        tag = "[OK      ]" if st == "registered" else "[MISSING ]" if st == "not_registered" else "[MISMATCH]"
        seq, ts = when.get(e["kid"], (None, None))
        extra = f"  Hedera #{seq} (consensus {ts})" if st == "registered" else f"  {st}"
        print(f"{tag} {e['kid']:9} {e['site']}/{e['source']:9} {e['pubkey'][:16]}...{extra}")
    if any(v.startswith("mismatch") for v in res.values()):
        print("\nRESULT: KEY MISMATCH (devices.json differs from the registered keys)")
        return 2
    if any(v == "not_registered" for v in res.values()):
        print("\nRESULT: NOT REGISTERED YET (start the gateway: it anchors the registry)")
        return 3
    print("\nRESULT: ALL KEYS REGISTERED")
    return 0


# --------------------------------------------------------------------------- verify
@dataclass
class BatchResult:
    batch_id: str
    start: int
    end: int
    ok: bool = True
    pending: bool = False
    reasons: list[str] = field(default_factory=list)
    root: str = ""
    hedera_root: str | None = None
    hedera_seq: int | None = None
    consensus: str | None = None
    n: int = 0
    proof_ok: bool | None = None
    kind: str = "batch"          # batch | settlement | settlement_sim
    flagged: bool = False        # settlement mismatch or unmetered: never anchored, nothing to compare
    summary: str = ""

    def fail(self, why: str) -> None:
        self.ok = False
        self.reasons.append(why)


@dataclass
class Report:
    results: list[BatchResult]

    @property
    def anchored(self) -> list[BatchResult]:
        return [r for r in self.results if not r.pending and not r.flagged]

    @property
    def verdict(self) -> str:
        if not self.anchored:
            return "NOT ANCHORED YET"
        return "UNTOUCHED" if all(r.ok for r in self.anchored) else "TAMPERED"


def _rows_from_signed_bodies(rows, keyring: Keyring, period_s: int, res: BatchResult, dep: dict,
                             site_id: str) -> list[dict]:
    """Re-verify every raw reading of `site_id`; derive all fields from the SIGNED body only.

    A row belongs to the site if its signed body (or its DB column, to catch rows that
    were moved) names a machine of that site. Only signed "measured" readings are
    returned: a simulated reading among real data is reported as tampering."""
    idx = machine_index(dep)
    out = []
    for r in rows:
        try:
            body = json.loads(r["body"])
        except ValueError:
            body = {}
        body_site = idx.get(body.get("machine"), {}).get("site")
        col_site = idx.get(r["machine"], {}).get("site")
        if site_id not in (body_site, col_site):
            continue
        if not body:
            res.fail(f"reading id {r['id']}: body is not JSON")
            continue
        kid = body.get("device")
        vk = keyring.get(kid) if isinstance(kid, str) else None
        if vk is None:
            res.fail(f"reading id {r['id']}: unknown signer {kid!r}")
        else:
            try:
                vk.verify(r["body"].encode("utf-8"), base64.b64decode(r["sig"]))
            except (BadSignatureError, ValueError):
                res.fail(f"{body.get('machine')} seq {body.get('seq')}: SIGNATURE INVALID (raw value modified)")
        cols = (r["kid"], r["machine"], r["seq"], r["ts"], r["site"], r["source"])
        if cols != (body.get("device"), body.get("machine"), body.get("seq"), body.get("ts"), body_site,
                    body.get("source")):
            res.fail(f"reading id {r['id']}: DB columns differ from the signed body")
        if period_start(int(body.get("ts", 0)), period_s) != res.start:
            res.fail(f"{body.get('machine')} seq {body.get('seq')}: signed ts is outside this period")
        if body_site != site_id:
            continue  # moved here from another site: already reported above
        if body.get("source") != "measured":
            res.fail(f"{body.get('machine')} seq {body.get('seq')}: source {body.get('source')!r} "
                     "found among real data (simulated data never enters real records)")
            continue
        out.append({"kid": kid, "machine": body.get("machine"), "seq": body.get("seq"),
                    "ts": body.get("ts"), "body": r["body"]})
    return out


def verify_batch(db: sqlite3.Connection, b, dep, keyring: Keyring, topic: str, fetch: Fetch,
                 machine: str | None, prev_hedera_root: str | None) -> BatchResult:
    period_s = b["period_end"] - b["period_start"]
    res = BatchResult(b["batch_id"], b["period_start"], b["period_end"])
    if b["hedera_seq"] is None:
        res.pending = True
        return res
    if b["hedera_topic"] != topic:
        res.fail(f"DB points to topic {b['hedera_topic']}, configured topic is {topic}")

    rows = db.execute("SELECT * FROM readings WHERE period_start=? ORDER BY machine, seq",
                      (b["period_start"],)).fetchall()
    signed = _rows_from_signed_bodies(rows, keyring, period_s, res, dep, b["site"])
    if not signed:
        res.fail("no raw readings left for this period")
        return res
    first = db.execute("SELECT record FROM records WHERE batch_id=? LIMIT 1", (b["batch_id"],)).fetchone()
    version = json.loads(first["record"]).get("v", 2) if first else None   # rebuilt in its own format
    records = rebuild_period(signed, dep, b["site"], b["period_start"], period_s,
                             **({"version": version} if version else {}))
    leaves = [record_leaf(r) for r in records]
    res.root = merkle_root(leaves).hex()
    res.n = len(records)

    msg = fetch(topic, b["hedera_seq"])
    res.hedera_seq, res.consensus = b["hedera_seq"], msg.get("_consensus_timestamp")
    if msg.get("type") != "batch" or msg.get("batch") != b["batch_id"] or msg.get("site") != b["site"]:
        res.fail(f"Hedera message #{b['hedera_seq']} is not the anchor of {b['batch_id']}")
        return res
    res.hedera_root = msg["root"]
    if res.root != msg["root"]:
        res.fail(f"recomputed root {res.root[:16]}... != Hedera root {msg['root'][:16]}...")
        stored = {r["machine"]: r["record"] for r in
                  db.execute("SELECT machine, record FROM records WHERE batch_id=?", (b["batch_id"],))}
        for rec in records:
            if stored.get(rec["machine"]) != record_bytes(rec).decode():
                res.reasons.append(f"  -> {rec['machine']}: raw data no longer matches the anchored record")
        if b["root"] != msg["root"]:
            res.reasons.append("  -> the root stored in the local DB was rewritten too (Hedera is the reference)")
    if msg.get("n") != len(records):
        res.fail(f"Hedera says {msg.get('n')} records, raw data gives {len(records)}")
    if prev_hedera_root is not None and msg.get("prev") != prev_hedera_root:
        res.fail("hash chain broken: prev root does not match the previous anchored batch")
    if machine:
        idx = next((i for i, r in enumerate(records) if r["machine"] == machine), None)
        if idx is not None and res.hedera_root:
            res.proof_ok = verify_proof(leaves[idx], merkle_proof(leaves, idx), bytes.fromhex(res.hedera_root))
    return res


def _meter_rows(rows, meter: str, keyring: Keyring, res: BatchResult) -> list[dict]:
    """Signed readings of one meter (attributed by the SIGNED body), signatures re-checked."""
    out = []
    for r in rows:
        try:
            body = json.loads(r["body"])
        except ValueError:
            body = {}
        if meter not in (body.get("machine"), r["machine"]):
            continue
        kid = body.get("device")
        vk = keyring.get(kid) if isinstance(kid, str) else None
        try:
            if vk is None:
                raise ValueError("unknown signer")
            vk.verify(r["body"].encode("utf-8"), base64.b64decode(r["sig"]))
        except (BadSignatureError, ValueError):
            res.fail(f"{meter} seq {body.get('seq')}: SIGNATURE INVALID (meter reading modified)")
        if body.get("machine") == meter:
            out.append({"seq": body.get("seq"), "ts": body.get("ts"), "body": r["body"]})
    return out


def verify_settlement(db: sqlite3.Connection, s, dep: dict, keyring: Keyring, topic: str, fetch: Fetch,
                      margin_pct: float) -> BatchResult:
    """Recompute a settlement from the signed meter readings and compare its fingerprint
    with the one anchored on Hedera. A mismatch or an unmetered period (never anchored)
    is reported as flagged."""
    res = BatchResult(s["id"], s["period_start"], s["period_start"], kind=s["type"])
    if s["hedera_seq"] is None:
        if s["status"] in ("mismatch", "unmetered", "warming_up"):
            res.flagged = True
            rec = json.loads(s["record"])
            res.end = rec.get("period_end", res.end)
            res.summary = f"{s['status'].upper()}: {rec.get('reason')}"
        else:
            res.pending = True
        return res
    if s["hedera_topic"] != topic:
        res.fail(f"DB points to topic {s['hedera_topic']}, configured topic is {topic}")
    msg = fetch(topic, s["hedera_seq"])
    res.hedera_seq, res.consensus = s["hedera_seq"], msg.get("_consensus_timestamp")
    if msg.get("type") not in ("settlement", "settlement_sim") or msg.get("id") != s["id"]:
        res.fail(f"Hedera message #{s['hedera_seq']} is not the settlement {s['id']}")
        return res
    res.end = msg["end"]
    pipe = next((p for p in pipes(dep, margin_pct) if p.id == msg["pipe"]), None)
    if pipe is None:
        res.fail(f"pipe {msg['pipe']} is not in site.json")
        return res
    if msg["type"] != pipe.settlement_type:
        res.fail(f"Hedera says {msg['type']} but {pipe.id} settles as {pipe.settlement_type}")
    rows = db.execute("SELECT * FROM readings WHERE period_start=? ORDER BY machine, seq",
                      (msg["start"],)).fetchall()
    sent = _meter_rows(rows, pipe.from_meter, keyring, res)
    recv = _meter_rows(rows, pipe.to_meter, keyring, res)
    try:
        # rebuilt in the format it was written in (v1 before site.json v4)
        rec = build_settlement(pipe, dep, msg["start"], msg["end"] - msg["start"], sent, recv,
                               version=json.loads(s["record"]).get("v", 1))
    except NotRealDataError as e:
        res.fail(f"{e} (simulated data never enters a real settlement)")
        return res
    if rec is None:
        res.fail("no meter readings left for this settlement")
        return res
    res.root, res.hedera_root = settlement_hash(rec), msg.get("sha256")
    res.n = rec["sent"]["n"] + rec["received"]["n"]
    res.summary = (f"sent {rec['e_sent_kwh']:.4f} kWh, received {rec['e_received_kwh']:.4f} kWh, "
                   f"loss {rec['loss_pct']} %")
    if res.root != res.hedera_root:
        res.fail(f"recomputed settlement {res.root[:16]}... != Hedera {str(res.hedera_root)[:16]}...")
    if (rec["e_sent_kwh"], rec["e_received_kwh"]) != (msg.get("sent_kwh"), msg.get("received_kwh")):
        res.fail(f"energies differ from Hedera: sent {msg.get('sent_kwh')} / received {msg.get('received_kwh')}")
    if rec["status"] != "ok":
        res.fail(f"recomputed status is {rec['status']} ({rec['reason']}) but it was anchored as ok")
    return res


def verify_db(db_path: str | Path, *, site: dict, keyring: Keyring, topic: str, fetch: Fetch,
              machine: str | None = None, t_from: int | None = None, t_to: int | None = None,
              margin_pct: float = DEFAULT_MARGIN_PCT) -> Report:
    """`site` is the deployment config in force for the audited periods (site.json v4; older
    periods: contract/legacy/site.v3.json). Batches and settlements."""
    db = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        batches = db.execute("SELECT * FROM batches ORDER BY site, period_start").fetchall()
        results: list[BatchResult] = []
        prev_by_site: dict[str, str | None] = {}
        machine_site = {m: i["site"] for m, i in machine_index(site).items()}
        for b in batches:
            in_range = ((t_from is None or b["period_end"] > t_from) and (t_to is None or b["period_start"] < t_to))
            if machine and in_range:
                has = db.execute("SELECT 1 FROM readings WHERE period_start=? AND machine=? UNION "
                                 "SELECT 1 FROM records WHERE batch_id=? AND machine=? LIMIT 1",
                                 (b["period_start"], machine, b["batch_id"], machine)).fetchone()
                in_range = has is not None and machine_site.get(machine) == b["site"]
            prev_root = prev_by_site.get(b["site"])
            r = verify_batch(db, b, site, keyring, topic, fetch, machine, prev_root) if in_range else None
            if r is not None:
                results.append(r)
            # check the per-site prev-root chain between consecutive verified batches
            prev_by_site[b["site"]] = r.hedera_root if (r is not None and r.hedera_root) else None
        meters = {p.id: (p.from_meter, p.to_meter) for p in pipes(site, margin_pct)}
        for s in db.execute("SELECT * FROM settlements ORDER BY period_start, id").fetchall():
            in_range = ((t_from is None or s["period_start"] >= t_from) and (t_to is None or s["period_start"] < t_to))
            if machine and machine not in meters.get(s["pipe"], ()):
                in_range = False
            if in_range:
                results.append(verify_settlement(db, s, site, keyring, topic, fetch, margin_pct))
        results.sort(key=lambda r: (r.start, r.kind != "batch", r.batch_id))
        return Report(results)
    finally:
        db.close()


# --------------------------------------------------------------------------- output
def _t(s: int) -> str:
    return dt.datetime.fromtimestamp(s, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def print_report(rep: Report, machine: str | None, title: str = "") -> None:
    if title:
        print(f"\n=== {title} ===")
    for r in rep.results:
        span = f"{_t(r.start)}-{_t(r.end)[11:]} UTC"
        if r.pending:
            print(f"[PENDING ] {r.batch_id}  {span}  not anchored yet (outbox)")
            continue
        if r.flagged:
            tag = {"UNMETERED": "[UNMETERD]", "WARMING_UP": "[WARMUP  ]"}.get(r.summary.split(":")[0], "[FLAGGED ]")
            print(f"{tag} {r.kind} {r.batch_id}  {span}  {r.summary} (not anchored)")
            continue
        tag = "[OK      ]" if r.ok else "[TAMPERED]"
        if r.kind == "batch":
            line = f"{tag} {r.batch_id}  {span}  {r.n} records  root {r.root[:16]}..."
        else:
            line = f"{tag} {r.kind} {r.batch_id}  {span}  {r.summary}  sha256 {r.root[:16]}..."
        if r.ok:
            line += f" == Hedera #{r.hedera_seq}"
            if r.consensus:
                line += f" (consensus {r.consensus})"
            if machine and r.proof_ok is not None:
                line += f"  {machine} inclusion proof {'OK' if r.proof_ok else 'FAILED'}"
        print(line)
        for why in r.reasons:
            print(f"           {why}")
    print(f"\nRESULT: {rep.verdict}")


def _ts(s: str | None) -> int | None:
    if not s:
        return None
    if s.isdigit():
        return int(s)
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp())


# --------------------------------------------------------------------------- tamper demo
def copy_db(src: Path, dst: Path) -> None:
    """Consistent copy of a live SQLite DB. The gateway runs in WAL mode, so a plain file
    copy can miss everything not yet checkpointed; the backup API includes the WAL."""
    s = sqlite3.connect(f"file:{Path(src).as_posix()}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def tamper_copy(src: Path, dst: Path, machine: str | None, site: dict) -> str:
    """Change one raw value in a COPY and also 'fix up' the local record + root, like a
    careful attacker would. Returns a description of the change."""
    copy_db(src, dst)
    db = sqlite3.connect(dst)
    db.row_factory = sqlite3.Row
    q = ("SELECT r.* FROM readings r JOIN batches b ON b.period_start=r.period_start AND b.site=r.site "
         "WHERE b.hedera_seq IS NOT NULL" + (" AND r.machine=?" if machine else "") +
         " ORDER BY r.period_start DESC, r.seq LIMIT 1")
    row = db.execute(q, (machine,) if machine else ()).fetchone()
    if row is None:
        raise SystemExit("no anchored reading to tamper with (run the gateway until a batch is anchored)")
    body = json.loads(row["body"])
    name = next((k for k, v in sorted(body["values"].items()) if isinstance(v, (int, float))), None)
    if name is None:
        raise SystemExit("reading has no numeric value to change")
    old = body["values"][name]
    new = round(old * 1.10 + 1, 3)
    body["values"][name] = new
    new_body = json.dumps(body, separators=(",", ":"))
    db.execute("UPDATE readings SET body=? WHERE id=?", (new_body, row["id"]))
    # careful attacker: rebuild the local record and root so the DB is self-consistent
    b = db.execute("SELECT * FROM batches WHERE period_start=? AND site=?",
                   (row["period_start"], row["site"])).fetchone()
    rows = db.execute("SELECT * FROM readings WHERE period_start=? AND site=? AND source='measured'",
                      (row["period_start"], b["site"])).fetchall()
    first = db.execute("SELECT record FROM records WHERE batch_id=? LIMIT 1", (b["batch_id"],)).fetchone()
    recs = rebuild_period(rows, site, b["site"], b["period_start"], b["period_end"] - b["period_start"],
                          version=json.loads(first["record"]).get("v", 2))
    for i, rec in enumerate(recs):
        db.execute("UPDATE records SET record=?, leaf=? WHERE batch_id=? AND machine=?",
                   (record_bytes(rec).decode(), record_leaf(rec).hex(), b["batch_id"], rec["machine"]))
    db.execute("UPDATE batches SET root=? WHERE batch_id=?",
               (merkle_root([record_leaf(r) for r in recs]).hex(), b["batch_id"]))
    db.commit()
    db.close()
    return f"{row['machine']} seq {row['seq']} ({b['batch_id']}): {name} {old} -> {new}, record + local root rewritten"


# --------------------------------------------------------------------------- CLI
def main(argv=None, fetch: Fetch | None = None, list_fetch: ListFetch | None = None) -> int:
    env = load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--machine")
    ap.add_argument("--from", dest="t_from", help="ISO time (UTC if no zone) or unix seconds")
    ap.add_argument("--to", dest="t_to")
    ap.add_argument("--db", default=env.get("GATEWAY_DB", "gateway/data/argonauts.db"))
    ap.add_argument("--site", default=env.get("SITE_JSON", "contract/site.example.json"))
    ap.add_argument("--devices", default="security/devices.json")
    ap.add_argument("--topic", default=env.get("HEDERA_TOPIC_ID"))
    ap.add_argument("--mirror", default=env.get("HEDERA_MIRROR_URL", "https://testnet.mirrornode.hedera.com"))
    ap.add_argument("--tamper-demo", action="store_true")
    ap.add_argument("--keys", action="store_true", help="check devices.json against the key registry on Hedera")
    ap.add_argument("--json", dest="json_out", help="--tamper-demo: also write the result as JSON (read by the dashboard)")
    a = ap.parse_args(argv)

    if not a.topic:
        print("HEDERA_TOPIC_ID not set (infra/.env or --topic)", file=sys.stderr)
        return 4
    if a.keys:
        try:
            return verify_keys(repo_path(a.devices), load_site(repo_path(a.site)), a.topic,
                               list_fetch or mirror_list_fetcher(a.mirror))
        except HederaUnavailable as e:
            print(f"cannot verify: {e}", file=sys.stderr)
            return 4
    db_path = repo_path(a.db)
    if not db_path.exists():
        print(f"no gateway database at {db_path}", file=sys.stderr)
        return 3
    site = load_site(repo_path(a.site))
    keyring = Keyring.from_devices_json(repo_path(a.devices))
    fetch = fetch or mirror_fetcher(a.mirror)
    kw = dict(site=site, keyring=keyring, topic=a.topic, fetch=fetch, machine=a.machine,
              t_from=_ts(a.t_from), t_to=_ts(a.t_to),
              margin_pct=float(env.get("SETTLEMENT_MARGIN_PCT", DEFAULT_MARGIN_PCT)))
    try:
        if not a.tamper_demo:
            rep = verify_db(db_path, **kw)
            print_report(rep, a.machine)
            return {"UNTOUCHED": 0, "TAMPERED": 2}.get(rep.verdict, 3)

        with tempfile.TemporaryDirectory(prefix="argonauts-tamper-") as tmp:
            copy = Path(tmp) / "tampered-copy.db"
            original = verify_db(db_path, **kw)
            print_report(original, a.machine, f"1) original database {db_path.name}")
            what = tamper_copy(db_path, copy, a.machine, site)
            print(f"\n=== 2) tampering with a COPY ({copy}) ===\nchanged {what}")
            tampered = verify_db(copy, **kw)
            print_report(tampered, a.machine, "3) verifying the tampered copy")
            print(f"\noriginal DB untouched on disk: {db_path}")
            ok = original.verdict == "UNTOUCHED" and tampered.verdict == "TAMPERED"
            if a.json_out:
                failing = [{"id": r.batch_id, "kind": r.kind, "period_start": r.start, "reasons": r.reasons[:4]}
                           for r in tampered.anchored if not r.ok]
                Path(a.json_out).write_text(json.dumps({"original": original.verdict, "tampered": tampered.verdict,
                                                        "changed": what, "failing": failing,
                                                        "passed": ok}), encoding="utf-8")
            print("DEMO " + ("PASSED: tampering detected" if ok else "UNEXPECTED RESULT"))
            return 0 if ok else 2
    except HederaUnavailable as e:
        print(f"cannot verify: {e}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
