# Verified feed for the AAS / OPC UA adapter (for Ons)

Everything the adapter needs comes from NATS, already checked by the gateway. Read-only:
the `aas` user may not publish anything.

| | |
|---|---|
| Server | `tls://<laptop>:4222` (NATS over TLS), CA `infra/nats/certs/ca.pem` |
| User | `aas`; password `NATS_PASS_AAS` in `infra/.env`: ask Mayssam (never in git or chat) |
| Subscribe (per site: `site1`, `site2`, `site3`) | `argonauts.<site>.*.verified`, `argonauts.<site>.*.record`, `argonauts.<site>.proof.status`, `argonauts.site1.settlement` / `argonauts.site2.settlement`, `argonauts.site3.settlement_sim` |
| Not allowed | raw `*.telemetry` (unchecked), wildcards across sites (`argonauts.*...`): subscribe site by site |

## 1. `argonauts.<site>.<machine>.verified`: live values, already verified

One message per machine every 5 s, published by the gateway **only after every check
passed**: Ed25519 signature of the board, the board may sign for that machine, `source`
matches the site, values match the contract types, clock within 5 min, sequence number
not replayed. Forged, altered, replayed or wrong-machine packets never appear on this
subject. Only the gateway can publish it.

Real message (16 Nov, running stack; `contract_hash` updated on 17 Nov: v4 + the twin's `drift_cusum`):
```json
{"v": 1, "kid": "esp32-01", "site": "site1", "machine": "heater_1", "source": "measured", "seq": 21087, "ts": 1794824909346, "body": "{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":21087,\"ts\":1794824909346,\"source\":\"measured\",\"values\":{\"P_heater\":215.915,\"duty\":0.72,\"cutoff_tripped\":false}}", "sig": "fZTOLy3If6yQpIxXeXvDmuWyUbBLu7Qy3WwvXE0RB3qYzQgyBtpXrd6wIt1vxswz5s7PqiXKLdMP81U7T9U6Bw==", "verified": {"at": 1794824909400, "gateway_version": "0.3.0", "contract_hash": "1a2f4f4cee7094783b3f1e9f6684f3ed435a058102bf24df66202410abd3e9be", "below_range": []}}
```

| Field | Meaning |
|---|---|
| `kid`, `site`, `machine` | signing board, site, machine (`contract/site.example.json`) |
| `source` | `measured` (site1, site2) or `simulated` (site3 = digital twin: still `simulated` here; verified means *checked*, not *measured*) |
| `seq`, `ts` | the board's sequence number and window time (Unix ms), copied from `body` |
| `body` | the signed text **exactly as received** (a string): `json.loads(body)["values"]` = the 5 s window, variable → number / bool / `null`; units in `docs/variables.md` |
| `sig` | the board's Ed25519 signature over `body` (base64) |
| `verified.at` | when the gateway accepted it (Unix ms) |
| `verified.gateway_version` | gateway that checked it |
| `verified.contract_hash` | SHA-256 of the `site.json` it was checked against (anchored on Hedera, topic `0.0.11444106`) |
| `verified.below_range` | variables read under their sensor's range: `["flow"]` when a pipe meter is below its YF-S201 minimum (`flow_range_min` 1.0 L/min), else `[]`. Valid reading; its settlement period is `unmetered` (`proof.status` `"unmetered": true`, never anchored) |

Twin example: `argonauts.site3.twin_tank_hot_1.verified` with `"kid": "esp32-03"`,
`"source": "simulated"`, values `{"T_top": 53.88, "T_upper": 52.14, "T_lower": 51.37, "T_bot": 51.4}`
(contract v4: 4 hot-tank layers).

Mapping hint: one AAS per machine (`machine` = asset id, `type` from `site.json`), the
`values` as OPC UA variables with the units of `docs/variables.md`, `ts` as source
timestamp, `verified.at` as server timestamp, and `kid` / `seq` / `contract_hash` as
provenance properties. Mark `Q_drive`, `Q_cold`, `COP_used`, `P_pump` as estimated, and
`Q_cold` as the emulated absorption chiller (not the Peltier's real cooling).

## 2. Re-checking a packet yourself (audit)

You do not have to: the gateway already did. For an audit trail, the signature can be
re-checked offline against the board's public key in `security/devices.json`
(`devices.<kid>.pubkey`, base64 Ed25519; `revoked` must be `false`):

```python
import base64, json
from nacl.signing import VerifyKey

devices = json.load(open("security/devices.json"))["devices"]

def recheck(msg: dict) -> dict:
    dev = devices[msg["kid"]]
    assert not dev["revoked"]
    VerifyKey(base64.b64decode(dev["pubkey"])).verify(msg["body"].encode(), base64.b64decode(msg["sig"]))
    body = json.loads(msg["body"])            # raises nacl.exceptions.BadSignatureError above if altered
    assert (body["device"], body["machine"], body["seq"]) == (msg["kid"], msg["machine"], msg["seq"])
    return body["values"]
```

Or with the repo's own code: `argosec.envelope.verify_envelope(json.dumps({k: msg[k] for k in
("v", "kid", "body", "sig")}).encode(), Keyring.from_devices_json("security/devices.json"))`.

## 3. The other subjects

| Subject | What | Format |
|---|---|---|
| `argonauts.<site>.<machine>.record` | per machine and period (1 min dev, 15 min real): avg/min/max, kWh, seq range, Merkle leaf | `docs/dashboard-api.md` §5 |
| `argonauts.<site>.proof.status` | batch / settlement proof: `pending`, `retrying`, `anchored` (Hedera link), `flagged` | §6 |
| `argonauts.site1.settlement`, `argonauts.site2.settlement` | pipe_12 energy sent vs received, `ok` / `mismatch` | §7 |
| `argonauts.site3.settlement_sim` | the twin's virtual pipe: never add it to real totals | §7 |

Latency added by the gateway (live test, 50 packets): a packet appears on `*.verified`
a median 16 ms (p95 41 ms) after the board's raw packet reaches NATS, including the
signature check and the database write.
