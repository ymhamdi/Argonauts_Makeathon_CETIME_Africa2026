"""Gateway settings from infra/.env (+ real environment variables)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from argosec.envfile import load_env, repo_path

PERIOD_PROD_S = 15 * 60
PERIOD_DEV_S = 60


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    site_path: Path
    devices_path: Path
    db_path: Path
    period_s: int
    dev: bool
    heartbeat_timeout_s: float = 15.0
    max_skew_s: float = 300.0
    close_grace_s: float = 10.0       # wait after a period ends before closing it
    status_republish_s: float = 30.0
    settlement_margin_pct: float = 5.0  # tolerance = pipe expected loss + margin
    twin_freshness_s: float = 15.0      # twin and measured values compared only if this close in time
    nats_url: str = "tls://localhost:4222"
    nats_ca: Path | None = None
    nats_user: str = "gateway"
    nats_password: str = field(default="", repr=False)
    hedera_network: str = "testnet"
    hedera_operator_id: str = ""
    hedera_operator_key: str = field(default="", repr=False)
    hedera_topic_id: str = ""
    hedera_mirror_url: str = "https://testnet.mirrornode.hedera.com"
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = field(default="", repr=False)
    retry_max_s: float = 300.0          # outbox backoff ceiling (dev: 30 s, so a demo recovers fast)

    @classmethod
    def from_env(cls, dev: bool | None = None, env: dict | None = None) -> "Settings":
        e = load_env() if env is None else env
        dev = _truthy(e.get("ARGONAUTS_DEV")) if dev is None else dev
        period = PERIOD_DEV_S if dev else PERIOD_PROD_S
        if e.get("GATEWAY_PERIOD_S"):  # test override (e.g. 5 s for integration tests)
            period = int(e["GATEWAY_PERIOD_S"])
        return cls(
            site_path=repo_path(e.get("SITE_JSON", "contract/site.example.json")),
            devices_path=repo_path(e.get("DEVICES_JSON", "security/devices.json")),
            db_path=repo_path(e.get("GATEWAY_DB", "gateway/data/argonauts.db")),
            period_s=period,
            dev=dev,
            heartbeat_timeout_s=float(e.get("GATEWAY_HEARTBEAT_TIMEOUT_S", 15)),
            max_skew_s=float(e.get("GATEWAY_MAX_SKEW_S", 300)),
            close_grace_s=float(e.get("GATEWAY_CLOSE_GRACE_S", 10)),
            settlement_margin_pct=float(e.get("SETTLEMENT_MARGIN_PCT", 5)),
            twin_freshness_s=float(e.get("TWIN_FRESHNESS_S", 15)),
            nats_url=e.get("NATS_URL", "tls://localhost:4222"),
            nats_ca=repo_path(e["NATS_CA"]) if e.get("NATS_CA") else None,
            nats_user=e.get("NATS_USER_GATEWAY", "gateway"),
            nats_password=e.get("NATS_PASS_GATEWAY", ""),
            hedera_network=e.get("HEDERA_NETWORK", "testnet"),
            hedera_operator_id=e.get("HEDERA_OPERATOR_ID", ""),
            hedera_operator_key=e.get("HEDERA_OPERATOR_KEY", ""),
            hedera_topic_id=e.get("HEDERA_TOPIC_ID", ""),
            hedera_mirror_url=e.get("HEDERA_MIRROR_URL", "https://testnet.mirrornode.hedera.com"),
            neo4j_uri=e.get("NEO4J_URI", "bolt://localhost:7687"),
            neo4j_user=e.get("NEO4J_USER", "neo4j"),
            neo4j_password=e.get("NEO4J_PASSWORD", ""),
            retry_max_s=float(e.get("GATEWAY_RETRY_MAX_S", 30 if dev else 300)),
        )
