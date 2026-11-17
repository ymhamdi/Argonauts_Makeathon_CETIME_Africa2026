"""Local SQLite store: raw readings (with signatures), anti-replay state, records,
batches, settlements, configs, the key registry and the outbox. One Store per thread
(WAL mode)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS readings (
    id           INTEGER PRIMARY KEY,
    kid          TEXT    NOT NULL,
    site         TEXT    NOT NULL,
    machine      TEXT    NOT NULL,
    source       TEXT    NOT NULL,       -- measured | simulated (from the signed body)
    seq          INTEGER NOT NULL,
    ts           INTEGER NOT NULL,       -- ms, signed
    rx_ts        INTEGER NOT NULL,       -- ms, gateway clock
    period_start INTEGER NOT NULL,       -- s
    body         TEXT    NOT NULL,       -- exact signed text
    sig          TEXT    NOT NULL,       -- base64
    UNIQUE (kid, seq)
);
CREATE INDEX IF NOT EXISTS readings_period ON readings (period_start, site, machine);

-- RFC 4303-style anti-replay window per device
CREATE TABLE IF NOT EXISTS device_seq (
    kid      TEXT PRIMARY KEY,
    last_seq INTEGER NOT NULL,
    window   TEXT    NOT NULL            -- bitmap as decimal string (bit i => last_seq - i seen)
);

CREATE TABLE IF NOT EXISTS records (
    machine      TEXT    NOT NULL,
    period_start INTEGER NOT NULL,
    batch_id     TEXT    NOT NULL,
    idx          INTEGER NOT NULL,
    record       TEXT    NOT NULL,       -- canonical JSON
    leaf         TEXT    NOT NULL,       -- hex
    PRIMARY KEY (machine, period_start)
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id      TEXT PRIMARY KEY,
    site          TEXT    NOT NULL,
    period_start  INTEGER NOT NULL,
    period_end    INTEGER NOT NULL,
    root          TEXT    NOT NULL,
    prev_batch_id TEXT,
    prev_root     TEXT,
    n             INTEGER NOT NULL,
    state         TEXT    NOT NULL,      -- pending | retrying | anchored
    neo4j         TEXT    NOT NULL DEFAULT 'pending',
    hedera_topic  TEXT,
    hedera_seq    INTEGER,
    hedera_tx     TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    created       INTEGER NOT NULL,
    UNIQUE (site, period_start)
);

-- one row per pipe and period: settlement (real) or settlement_sim (twin / virtual pipe)
CREATE TABLE IF NOT EXISTS settlements (
    id           TEXT PRIMARY KEY,       -- <pipe>:<period_start>
    type         TEXT    NOT NULL,       -- settlement | settlement_sim
    pipe         TEXT    NOT NULL,
    from_site    TEXT    NOT NULL,
    to_site      TEXT    NOT NULL,
    period_start INTEGER NOT NULL,
    record       TEXT    NOT NULL,       -- canonical JSON
    sha256       TEXT    NOT NULL,       -- of record
    status       TEXT    NOT NULL,       -- ok | mismatch | unmetered | warming_up
    state        TEXT    NOT NULL,       -- pending | retrying | anchored | flagged | unmetered | warming_up
    hedera_topic TEXT,
    hedera_seq   INTEGER,
    hedera_tx    TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    created      INTEGER NOT NULL
);

-- key registry entries (kid, pubkey, site, machines, date) anchored on Hedera as type "config"
CREATE TABLE IF NOT EXISTS key_registry (
    hash         TEXT PRIMARY KEY,       -- sha256 of the canonical entry
    kid          TEXT    NOT NULL,
    entry        TEXT    NOT NULL,       -- canonical JSON (= the Hedera message)
    state        TEXT    NOT NULL,       -- pending | anchored
    hedera_topic TEXT,
    hedera_seq   INTEGER,
    hedera_tx    TEXT,
    created      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS configs (
    hash         TEXT PRIMARY KEY,
    site         TEXT    NOT NULL,
    path         TEXT    NOT NULL,
    valid        INTEGER NOT NULL,
    state        TEXT    NOT NULL,       -- pending | anchored
    hedera_topic TEXT,
    hedera_seq   INTEGER,
    hedera_tx    TEXT,
    created      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY,
    kind       TEXT    NOT NULL,
    ref        TEXT    NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    next_at    REAL    NOT NULL,
    last_error TEXT,
    created    REAL    NOT NULL,
    done_at    REAL,
    UNIQUE (kind, ref)
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- periods in which a site's STM32 reported boot_safe (signed heartbeats): warming up, before
-- the first setpoint; their settlements are "warming_up", not a metering result
CREATE TABLE IF NOT EXISTS warmups (
    site         TEXT    NOT NULL,
    period_start INTEGER NOT NULL,
    PRIMARY KEY (site, period_start)
);
"""

REPLAY_WINDOW = 64
SCHEMA_VERSION = "2"


class SchemaError(RuntimeError):
    pass


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(readings)")}
        if cols and "site" not in cols:
            self.db.close()
            raise SchemaError(f"{path} was written by the single-site gateway (schema v1). "
                              "Move it away and restart (a new DB is created).")
        self.db.executescript(SCHEMA)
        self.set_meta("schema_version", SCHEMA_VERSION)

    def close(self) -> None:
        self.db.close()

    # ---------------------------------------------------------------- tx helper
    def tx(self):
        return _Tx(self.db)

    # ---------------------------------------------------------------- warm-up (boot_safe periods)
    def mark_warmup(self, site: str, start: int) -> None:
        self.db.execute("INSERT OR IGNORE INTO warmups(site, period_start) VALUES(?,?)", (site, start))

    def warming_up(self, site: str, start: int) -> bool:
        return self.db.execute("SELECT 1 FROM warmups WHERE site=? AND period_start=?",
                               (site, start)).fetchone() is not None

    # ---------------------------------------------------------------- meta
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ---------------------------------------------------------------- anti-replay
    def check_and_mark_seq(self, kid: str, seq: int) -> bool:
        """Accept seq once. Inside a transaction. Returns False for replays / too old."""
        r = self.db.execute("SELECT last_seq, window FROM device_seq WHERE kid=?", (kid,)).fetchone()
        if r is None:
            self.db.execute("INSERT INTO device_seq(kid,last_seq,window) VALUES(?,?,?)", (kid, seq, "1"))
            return True
        last, window = r["last_seq"], int(r["window"])
        if seq > last:
            shift = seq - last
            window = ((window << shift) | 1) & ((1 << REPLAY_WINDOW) - 1) if shift < REPLAY_WINDOW else 1
            last = seq
        else:
            off = last - seq
            if off >= REPLAY_WINDOW or window & (1 << off):
                return False
            window |= 1 << off
        self.db.execute("UPDATE device_seq SET last_seq=?, window=? WHERE kid=?", (last, str(window), kid))
        return True

    # ---------------------------------------------------------------- readings
    def insert_reading(self, *, kid, site, machine, source, seq, ts, rx_ts, period_start, body, sig) -> None:
        self.db.execute(
            "INSERT INTO readings(kid,site,machine,source,seq,ts,rx_ts,period_start,body,sig) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (kid, site, machine, source, seq, ts, rx_ts, period_start, body, sig))

    def readings_for_period(self, period_start: int, site: str | None = None,
                            source: str | None = None, machine: str | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM readings WHERE period_start=?", [period_start]
        for col, val in (("site", site), ("source", source), ("machine", machine)):
            if val is not None:
                q += f" AND {col}=?"
                args.append(val)
        return self.db.execute(q + " ORDER BY machine, seq", args).fetchall()

    def sites_with_readings(self, period_start: int, source: str = "measured") -> list[str]:
        rows = self.db.execute("SELECT DISTINCT site FROM readings WHERE period_start=? AND source=? "
                               "ORDER BY site", (period_start, source)).fetchall()
        return [r[0] for r in rows]

    def periods_to_close(self, after: int, until: int) -> list[int]:
        rows = self.db.execute(
            "SELECT DISTINCT period_start FROM readings WHERE period_start>? AND period_start<=? "
            "ORDER BY period_start", (after, until)).fetchall()
        return [r[0] for r in rows]

    # ---------------------------------------------------------------- batches / records
    def last_batch(self, site: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM batches WHERE site=? ORDER BY period_start DESC LIMIT 1",
                               (site,)).fetchone()

    def insert_batch(self, row: dict[str, Any], records: Iterable[dict[str, Any]]) -> None:
        cols = ",".join(row)
        self.db.execute(f"INSERT INTO batches({cols}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
        for r in records:
            self.db.execute("INSERT INTO records(machine,period_start,batch_id,idx,record,leaf) VALUES(?,?,?,?,?,?)",
                            (r["machine"], r["period_start"], r["batch_id"], r["idx"], r["record"], r["leaf"]))

    def batch(self, batch_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM batches WHERE batch_id=?", (batch_id,)).fetchone()

    def batch_records(self, batch_id: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM records WHERE batch_id=? ORDER BY idx", (batch_id,)).fetchall()

    def update_batch(self, batch_id: str, **fields) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE batches SET {sets} WHERE batch_id=?", (*fields.values(), batch_id))

    # ---------------------------------------------------------------- settlements
    def insert_settlement(self, row: dict[str, Any]) -> None:
        cols = ",".join(row)
        self.db.execute(f"INSERT INTO settlements({cols}) VALUES({','.join('?' * len(row))})",
                        tuple(row.values()))

    def settlement(self, sid: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM settlements WHERE id=?", (sid,)).fetchone()

    def update_settlement(self, sid: str, **fields) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE settlements SET {sets} WHERE id=?", (*fields.values(), sid))

    # ---------------------------------------------------------------- key registry
    def upsert_key_entry(self, *, hash: str, kid: str, entry: str, now: float) -> bool:
        """True if this exact entry is new (needs anchoring)."""
        cur = self.db.execute("INSERT INTO key_registry(hash,kid,entry,state,created) VALUES(?,?,?, 'pending', ?) "
                              "ON CONFLICT(hash) DO NOTHING", (hash, kid, entry, int(now)))
        return cur.rowcount == 1

    def key_entry(self, h: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM key_registry WHERE hash=?", (h,)).fetchone()

    def update_key_entry(self, h: str, **fields) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE key_registry SET {sets} WHERE hash=?", (*fields.values(), h))

    # ---------------------------------------------------------------- configs
    def upsert_config(self, *, hash, site, path, valid) -> None:
        self.db.execute(
            "INSERT INTO configs(hash,site,path,valid,state,created) VALUES(?,?,?,?, 'pending', ?) "
            "ON CONFLICT(hash) DO NOTHING", (hash, site, str(path), int(valid), int(time.time())))

    def config(self, h: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM configs WHERE hash=?", (h,)).fetchone()

    def update_config(self, h: str, **fields) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE configs SET {sets} WHERE hash=?", (*fields.values(), h))

    # ---------------------------------------------------------------- outbox
    def enqueue(self, kind: str, ref: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        # re-enqueueing a finished item re-arms it (e.g. Config node rewritten after anchoring)
        self.db.execute("INSERT INTO outbox(kind,ref,next_at,created) VALUES(?,?,?,?) "
                        "ON CONFLICT(kind,ref) DO UPDATE SET done_at=NULL, attempts=0, "
                        "next_at=excluded.next_at WHERE outbox.done_at IS NOT NULL",
                        (kind, ref, now, now))

    def due(self, now: float, limit: int = 20, backend: str | None = None) -> list[sqlite3.Row]:
        """Due outbox items, oldest first; `backend` = "hedera" | "neo4j" (kind prefix)."""
        if backend is None:
            return self.db.execute("SELECT * FROM outbox WHERE done_at IS NULL AND next_at<=? "
                                   "ORDER BY id LIMIT ?", (now, limit)).fetchall()
        return self.db.execute("SELECT * FROM outbox WHERE done_at IS NULL AND next_at<=? AND kind LIKE ? ESCAPE '\\' "
                               "ORDER BY id LIMIT ?", (now, f"{backend}\\_%", limit)).fetchall()

    def defer_backend(self, backend: str, until: float) -> None:
        """A backend is down: hold all its pending items until `until` (no attempt counted)."""
        self.db.execute("UPDATE outbox SET next_at=MAX(next_at, ?) WHERE done_at IS NULL AND kind LIKE ? ESCAPE '\\'",
                        (until, f"{backend}\\_%"))

    def wake_backend(self, backend: str, now: float) -> int:
        """A backend is back: everything it still owes is due now (flushed oldest first)."""
        return self.db.execute("UPDATE outbox SET next_at=? WHERE done_at IS NULL AND kind LIKE ? ESCAPE '\\' AND next_at>?",
                               (now, f"{backend}\\_%", now)).rowcount

    def pending_outbox(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM outbox WHERE done_at IS NULL ORDER BY id").fetchall()

    def outbox_done(self, oid: int, now: float) -> None:
        self.db.execute("UPDATE outbox SET done_at=?, last_error=NULL WHERE id=?", (now, oid))

    def outbox_failed(self, oid: int, attempts: int, next_at: float, error: str) -> None:
        self.db.execute("UPDATE outbox SET attempts=?, next_at=?, last_error=? WHERE id=?",
                        (attempts, next_at, error[:500], oid))


class _Tx:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def __enter__(self):
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, *_):
        self.db.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True)
