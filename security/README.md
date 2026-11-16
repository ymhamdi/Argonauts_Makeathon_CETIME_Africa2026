# security/ — keys, signatures, Merkle proofs, audit

| Path | What |
|---|---|
| `argosec/` | Python library used by the gateway and the verifier: `envelope` (Ed25519 sign/verify), `merkle`, `records` (canonical 15-min record), `siteconfig` (site.json checks + hash), `keys`, `envfile` |
| `keytool.py` | per-device Ed25519 keys: `gen`, `gen --rotate`, `list`, `nvs` (ESP32 provisioning CSV), `revoke` |
| `devices.json` | **public** keys (committed). Private keys: `keys/<kid>.key` (gitignored, never printed) |
| `../firmware/esp32/sign_packet/` | ESP-IDF component `argonauts_sign` (libsodium, `sign_packet()`, seq + source in NVS), C ↔ Python test vectors, README for Haffouz |
| `tools/sim_nodes.py`, `tools/rig_model.py`, `tools/demo_overclaim.py` | dev mode: the 3 nodes simulated (signed, MQTT/TLS) on an energy-balanced rig model with STM32 modes (`docs/models.md`); site1 over-claim demo |
| `tools/fake_device.py` | fake ESP32 over MQTT+TLS, incl. `--attack badsig|replay|wrongkey|foreign` |
| `verify.py` | independent audit: raw signed data → records → Merkle root vs. Hedera mirror node → **UNTOUCHED / TAMPERED** |
| `argosec/registry.py` | key registry: (kid, pubkey, site, machines, date) anchored on Hedera as `type: config, kind: key`; `verify.py --keys` checks `devices.json` against it |

## Audit

```sh
python security/verify.py --machine heater_1 --from 2026-11-13T10:00 --to 2026-11-13T12:00
python security/verify.py --tamper-demo --machine heater_1
```

The verifier trusts only the signed raw bodies, `devices.json`, `site.json`, the topic
id in `infra/.env` and Hedera. It re-checks every signature, rebuilds every record and
root from the signed bodies, and compares with the root on Hedera. It also checks
the `prev` chain and, with `--machine`, the machine's Merkle inclusion proof. Roots,
records and topic ids stored in the gateway DB are never trusted.

`--tamper-demo` copies the DB to a temp folder and changes one raw value in the copy.
Like a careful attacker, it also rewrites the local record and root. The copy comes
out **TAMPERED** (signature invalid + root ≠ Hedera); the original stays **UNTOUCHED**.

Exit codes: 0 UNTOUCHED, 2 TAMPERED, 3 nothing anchored yet, 4 Hedera unreachable.

## Threats covered

| Attack | Stopped by |
|---|---|
| Forged / modified telemetry | Ed25519 signature over the exact body bytes |
| Replayed packet | per-device seq, 64-wide anti-replay window persisted by the gateway |
| Board A signing for machine B | `site.json` device binding (gateway) + NATS publish ACL (broker) |
| Editing the laptop DB afterwards | Merkle root anchored on Hedera + `verify.py` |
| Deleting / moving readings | root and record count change → mismatch with Hedera |
| Posting fake roots to the topic | topic submit key = operator key |
| Swapping a device public key in `devices.json` | key registry on Hedera + `verify.py --keys` |
| Over-billing across the pipe (site1 over-claims what it sent, site2 what it received) | two-sided signed metering, `argosec/settlement.py`: mismatch flag instead of a settlement; anchored settlements re-checked by `verify.py` |
| Twin (simulated) data sold as real | `source` inside the signed body, gateway `source_mismatch`, record/settlement builders refuse simulated rows, twin only settles to `settlement_sim` |
| Sniffing / MITM on WiFi | TLS (dev CA) on MQTT / NATS / WebSocket |
| Dashboard compromise | dashboard user is read-only (`deny >`) |

Not covered (yet): a physically stolen board (enable NVS + flash encryption, then
`keytool.py revoke`), and a compromised laptop *before* a period is anchored
(the window is at most 15 min + outbox delay).
