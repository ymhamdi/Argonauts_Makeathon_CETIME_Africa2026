# aas/: contract → Asset Administration Shell → read-only OPC UA

**Author: Ons Sassi** (branch `nouvelle-version`, `argonauts_aas_v3/`, commit `d845e05`).
Integrated here as one package on contract **v4** by Mayssam: same design and code, minus
the v1 tooling, plus the v4 fields (details at the end).

Data path: **ESP32 → NATS → gateway (signature, binding, values, clock, replay) →
`*.verified` → this adapter (AAS mapping) → OPC UA → UAExpert**. It never reads raw
`*.telemetry`; NATS user `aas` is read-only.

From `contract/site.example.json` (the only contract; no copy here) it produces:

1. a **contract check**: the gateway's own (`argosec.siteconfig`), so the AAS never accepts
   a contract the gateway refuses; `contract_hash` = the gateway's `verified.contract_hash`
2. the **AAS** (IEC 63278, basyx-python-sdk): 7 Types (one per `machine_type`), 17
   Instances (`derivedFrom` their Type), 116 submodels, written deterministically
3. a **read-only OPC UA server** (asyncua) fed live by the verified feed
4. optionally a push to an Eclipse BaSyx server (REST, untested; `docker-compose.basyx.yml`)

## Run (from the repo root, stack venv)

```powershell
pip install -r aas\requirements.txt          # + the stack's security package (already in .venv)
python -m aas validate                       # contract check + hash
python -m aas demo5                          # valid contract ACCEPTED (AAS built), 75 degC chiller REJECTED with the reason
python -m aas build                          # gateway/data/aas/aas.json (generated, not committed)
python -m aas serve --nats tls://localhost:4222 --nats-ca infra\nats\certs\ca.pem --nats-env-file infra\.env
python -m aas status                         # what the running server shows
```

On the demo laptop `python scripts\demo.py start` starts the server for you and
`python scripts\demo.py aas` / `opcua` check it (`docs/demo-checklist.md`). The NATS
password `NATS_PASS_AAS` is read from `infra/.env` (or the environment), never printed.
UAExpert: `opc.tcp://<laptop>:4840/argonauts`, security None (or Basic256Sha256 with
`--secure` after `python -m aas certs`), then `Objects / Argonauts`.

## AAS (`python -m aas build`)

- **Type** `urn:argonauts:aas:type:<type>`: `TechnicalData` (template: parameters + unit,
  variant) and `OperationalData` (template: variables, unit, `kind`, `agg`, `formula`).
- **Instance** `urn:argonauts:aas:instance:<machine>`, `derivedFrom` its Type:

| Submodel | Content |
|---|---|
| `Nameplate` | `MachineId`, `MachineType`, `Variant`, `SiteId`, `SiteName`, `Device`, `Source`, `Simulated` (true on site3), `TwinOf`, `Emulates` |
| `TechnicalData` | one Property per parameter; qualifiers `unit` + `source` or `estimated_by`, `to_measure`, `note` |
| `EnergyModel` | `theta` = `estimated_by` parameters; `Identified`; `ModelVersion` `site.json-v4` |
| `OperationalData` | one Property per variable; qualifiers `unit`, `kind`, `agg`, `optional`, `formula`, `shared_from`, `opcua_path` |
| `Topology` | `Feeds` / `FedBy` + `Pipes`: `pipe_12` (physical) and `pipe_13` (`Virtual`), `ExpectedLossPct`, `LossTolerancePct` |
| `Provenance` | Hedera topic `0.0.11444106`, `ContractHash`, `SignedBy`, `NatsSubject`, `LatestRoot` (live in OPC UA) |

## OPC UA (`python -m aas serve`)

```
Objects / Argonauts /
  Contract/      Version, Deployment, ContractHash, HederaTopic, HederaTopicUrl, Feed, FeedConnected, LastMessageAt
  <site>/        Name, Source, Simulated
    Proof/       LatestRoot, LatestBatch, BatchState, HederaSeq, HederaTx, UpdatedAt   (site3: "n/a (simulated)")
    <machine>/   Type, Variant, Device, Simulated, TwinOf, Online
      TechnicalData/  parameters (UNECE EngineeringUnits; source / estimated_by / to measure)
      Telemetry/      the type's variables: SourceTimestamp = board ts, ServerTimestamp = verified.at
      Provenance/     Kid, Seq, ContractHash, ContractHashMatches, GatewayVersion, VerifiedAt, Source, HederaTopic,
                      LatestRoot, BelowRange
      Record/         last period: Batch, PeriodStart/End, N, SeqFirst/Last, Leaf, kWh_<var>
  Pipes/<pipe>/  From, To, Carrier, Kind, Virtual, ExpectedLossPct, LossTolerancePct
    Settlement/  Id, Status, Unmetered, BelowRangeSent, BelowRangeReceived, LossPct, ESentKWh, EReceivedKWh,
                 TolerancePct, PeriodStart, Reason, State
```

- Read-only: every node is `CurrentRead`.
- Before its first message a node reads `BadWaitingForInitialData` (DateTimes are created
  typed with a 1970 placeholder, so no `BadInternalError`).
- Shared sensors are filled from the machine that signs them: `pump_1.flow_rate` =
  `meter_out_1.flow`, `chiller_1.T_drive` = `meter_in_2.T_supply`.
- A value in `verified.below_range` (pipe flow under the YF-S201's 1.0 L/min) is written with
  status `UncertainSensorNotAccurate`; its settlement period is `Unmetered`.
- The twin site (site3) is never batched: its `Proof` says `n/a (simulated)`.
- `Record/Estimated` lists what the gateway estimated in that record (v4: `pump_*.P_pump` =
  `P_nominal × duty`, since the v4 frames carry no pump power; `kWh_P_pump` is that estimate).
- `WarmingUp` (Proof, Settlement, Record): a board was in `boot_safe` in that period (start-up,
  before the first setpoint). Such a settlement has `Status` `warming_up`: not a metering result.

## What changed from `nouvelle-version` (integration, contract v4)

- One package `aas/` (was `argonauts_aas_v3/argonauts_aas/argonauts_aas/`); default contract =
  `contract/site.example.json`; no contract copy, no `examples/v3/`, no committed `out/aas.json`.
- Removed the v1 tooling: `aas_builder_v1.py`, `opcua_legacy.py`, `api.py`,
  `dashboard_server.py`, `validator.py`, `dashboard/`, `contract/legacy/`, the `add` and
  `dashboard` commands, `test_legacy_v1.py`.
- `contract_v3.py` → `contract.py`: validation, hash and variable resolution from
  `argosec.siteconfig` (the gateway's code); the read-only views kept.
- v4: 4 hot-tank layers, type `teg` + `teg_1`, `vib_rms`, shared `T_drive`, `T_clamp`,
  `to_measure` qualifier, `verified.below_range`, settlement v2 + `unmetered`.
- OPC UA: DateTime start values, site3 Proof `n/a (simulated)`; deterministic AAS JSON;
  pinned `requirements.txt`; English messages; `status` command.
