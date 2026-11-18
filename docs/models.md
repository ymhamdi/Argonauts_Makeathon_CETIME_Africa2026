# Models (for Haffouz and Ons)

What the planner sends, and the physical model the dev-mode simulator runs (so the MPC
and the twin can be tested without the rig). Contract: `contract/site.example.json`;
variables and units: [`docs/variables.md`](variables.md); UART and STM32 modes:
[`docs/uart.md`](uart.md) §5.

## 1. Planner → setpoint keeper (Haffouz)

**Publish `setpoint_request` with the planner user; the keeper handles the 10 s keep-alive.**

```
your MPC / fixed schedule ──setpoint_request──► setpoint keeper ──setpoint every 10 s──► ESP32 ──UART──► STM32
   (NATS user planner, any rate)                  (python -m argogw.keeper, user controller)
```

* Subject: `argonauts.<site>.<machine>.setpoint_request`, for `heater_1`, `pump_1`
  (site1), `chiller_1`, `pump_2` (site2). NATS refuses anything else from `planner`,
  including publishing `.setpoint` directly.
* Payload: `{"value": 0.72, "ttl_s": 900, "ts": 1794821300000, "plan_id": "mpc-0905"}`.
  Only `value` (duty 0..1) is required. `ttl_s` ≤ 900 (default 900): how long the keeper
  may keep this value alive. `ts` = Unix ms when you decided (optional). `plan_id` ≤ 64
  characters, shows up in the keeper log and in every setpoint.
* Send one request per actuator per decision (every 5 min, `control.decision_period_s`).
  Re-sending the same value is fine (it refreshes the 15 min).
* Use `nc.request(...)` to get the answer: `{"ok": true, "setpoint_id": 12, "valid_until": …}`
  or `{"ok": false, "reason": "out_of_range", "detail": "value 1.2 outside 0..1"}`.
  Reasons: `unknown_machine`, `wrong_site`, `twin_machine`, `not_an_actuator`,
  `malformed`, `bad_var`, `bad_value`, `out_of_range`, `bad_ttl`, `expired`, `clock_skew`.
* **If your planner stops**, the keeper keeps the last plan alive for at most 15 min
  (`control.setpoint_request_stale_s`), then stops; 60 s later the STM32 runs its local
  fixed schedule (`local_fallback`). A stale plan is never followed for hours.
* Do not address the twin (`twin_*`): the keeper mirrors each setpoint to the twin of
  that machine, so the twin runs your plan too.
* The STM32 always clips and keeps its interlocks (heater clamp `T_clamp` 59 °C, KSD301
  60 °C, Peltier off while `T_drive < T_drive_min` 45 °C, `T_min`): a setpoint is a request.
* **Your hard bound: `control.T_max_mpc` = 55 °C** on `tank_hot_1.T_top` (`site.json` v4).
  Plan under it; the STM32 clamp (59) and the KSD301 (60) are the safety net, not the
  operating limit. `T_drive` (for the Peltier gate) is `meter_in_2.T_supply`.
* The pipe flowmeters (YF-S201) read from **1.0 L/min**: a `pump_1` duty below 0.5 (2 L/min
  max) makes the period's settlement `unmetered` (`docs/dashboard-api.md` §7).
* Python (nats-py, inside an `async def`):

```python
import json, ssl, nats
ctx = ssl.create_default_context(cafile="infra/nats/certs/ca.pem")
nc = await nats.connect("tls://<laptop>:4222", tls=ctx, user="planner", password=NATS_PASS_PLANNER)
for machine, site, duty in (("heater_1", "site1", 0.72), ("pump_1", "site1", 0.6),
                            ("chiller_1", "site2", 0.2), ("pump_2", "site2", 0.6)):
    r = await nc.request(f"argonauts.{site}.{machine}.setpoint_request",
                         json.dumps({"value": duty, "plan_id": "mpc-0905"}).encode(), timeout=3)
    print(machine, json.loads(r.data))
```

**Reading the plant: subscribe to `argonauts.<site>.<machine>.verified`**, not raw
`*.telemetry` (the planner user cannot read raw packets any more). It carries only
packets that passed every gateway check (signature, device-machine binding, values,
clock, replay); `json.loads(msg["body"])["values"]` is the 5 s window, `ts` its time in
ms. Format: [`docs/aas-feed.md`](aas-feed.md). The RLS estimator reads the same feed
(and `*.record` for period summaries); the STM32 mode is in `*.heartbeat`.

```python
async def on_verified(m):
    d = json.loads(m.data)
    values = json.loads(d["body"])["values"]          # e.g. tank_hot_1: {"T_top": 53.8, ...}
    state[d["machine"]] = (d["ts"], values)
for site in ("site1", "site2"):
    await nc.subscribe(f"argonauts.{site}.*.verified", cb=on_verified)
```

Until your planner runs, `scripts/demo_planner.py` does exactly this with a fixed plan
(heater 0.72, pumps 0.6, Peltier 0.2). Start with `python scripts/demo.py start
--no-planner` when yours takes over. The password is `NATS_PASS_PLANNER` in
`infra/.env` (ask Mayssam; never in git or chat).

## 2. Rig model of the simulator (`security/tools/rig_model.py`)

Energy-balanced at every 1 s step: **heat in = heat stored + heat lost + heat sent**.
Over a simulated hour with plan changes, the signed values balance within 0.1 %
(`security/tests/test_sim_nodes.py`, fails above 5 %).

| Part | Model | Parameters |
|---|---|---|
| Heater | `P = P_nominal · duty`; 70 % of it into the top layer (plume), 30 % into the upper layer | `P_nominal` 300 W |
| Hot tank | 4 layers (bottom, lower, upper, top = `T_bot`, `T_lower`, `T_upper`, `T_top`), each `C/4`; return water enters the bottom and rises, the pipe draws from the top; mixing 2 W/K between adjacent layers; loss `UA_loss/4 · (T_layer − T_amb)` | `volume_m3` 0.002 (C = 8.4 kJ/K, to measure), `UA_loss` 0.5 W/K |
| Pump 1 / pipe flow | `flow = flow_max · duty` | `flow_max` 2 L/min |
| pipe_12 | supply and return legs, each `T_out = T_amb + (T_in − T_amb)·exp(−UA_leg/ṁc_p)` | `UA_leg` 0.19 W/K: ≈ 5 % loss (`expected_loss_pct`) |
| Node 2 drive exchanger | `Q_drive = UA_drive · (T_mean − T_amb)` (stands in for the absorption chiller's generator); `T_drive` = the inlet temperature `meter_in_2.T_supply` | `UA_drive` 6.5 W/K |
| Peltier | `P_peltier = P_nominal · duty`; real cooling `P · max(0, 0.7 − 0.02·lift) − 0.2·lift` (a few W), hot side on its own heatsink | `P_nominal` 60 W |
| Cold tank | small insulated container, well mixed, `C dT/dt = UA_loss·(T_amb − T_cold) − Q_pelt` | `volume_m3` 0.001 (design, to measure), `UA_loss` 0.3 W/K |
| Ambient | drifts ±0.6 K over 2 h | site1 24 °C, site2 23 °C |
| KSD301 | opens at the heater's `T_max` 60 °C (top), closes at 50 °C, cuts the heater by itself | |
| Optional sensors | `pump_1.vib_rms ≈ 0.15 + 2·duty` m/s², `teg_1.V_teg ≈ 0.025·(T_top − T_amb)` V: stand-in laws, logged only | |

With the demo plan (heater 0.72, pump 0.6, Peltier 0.2) the rig settles at: hot tank
top 53.8 / upper 52.1 / lower 51.4 / bottom 51.4 °C, 216 W in, 14 W tank loss, **200 W
sent**, 2.4 K across `pipe_12` at 1.2 L/min, **189 W `Q_drive`** (5.5 % pipe loss),
`T_drive` 53.8 °C, cold tank 11.7 °C with the Peltier drawing 12 W (estimated
`P_nominal × duty`). `Q_cold` = 0.7 × 189 = 132 W is the **emulated
absorption chiller (software COP law), not the Peltier's real cooling** (≈ 3 W here).
Heater at 100 % for hours: the STM32 clamps it at `T_clamp` 59 °C, the KSD301 never
opens. The MPC should never get there: its bound is `T_max_mpc` 55 °C.

## 3. STM32 model (same file, `Stm32`)

| Mode | When | Duties |
|---|---|---|
| `boot_safe` | after start, before the first setpoint | `duty_boot_safe`: heater 0, pumps 0.3, Peltier 0 |
| `remote` | a setpoint arrived < 60 s ago | the setpoints (clipped to 0..1) |
| `local_fallback` | 60 s without one | local thermostat (`docs/uart.md` §5.2, as the firmware): heater 1.0 at T_top ≤ 50 °C, 0 from 53 °C; pumps 0.6 (1.2 L/min, inside the YF-S201 range: metered); Peltier 0.5 from T_cold ≥ 12 °C, 0 at 10 °C |

Interlocks in every mode: heater 0 at `T_clamp` (59 °C, released at 57 °C) and while
the KSD301 is open; Peltier 0 while `T_drive < T_drive_min` (45 °C, released at 46 °C;
`T_drive` = `meter_in_2.T_supply`) or at `T_min` (5 °C). The
real fixed schedule is Haffouz's firmware (`docs/uart.md` §5.2); the simulator's is a
conservative placeholder. `python scripts/demo.py netcut` shows the sequence on site2:
offline, back in `local_fallback`, `remote` again on the next keep-alive.

## 4. Twin (Ons)

The simulated twin (`site3`) runs the same 4-layer rig model with its own parameter estimates
(`UA_loss` +10 %, `UA_drive` −3 %), fed with the mirrored setpoints; it has no pumps, so
it assumes pump duty 0.6 in `remote`. It stays within the divergence thresholds of
`site3` (2 °C, 25 W, 0.3 L/min, 0.1) unless `demo.py divergence` biases it.

### Twin residuals: divergence and drift (gateway `argogw/twin.py`)

Residual r = twin − measured, per variable compared (same name and unit on both sides),
values at most 15 s apart. Two detectors, both "raised" once and "cleared" once:

| Detector | Rule | Catches |
|---|---|---|
| `twin_divergence` | \|r\| > divergence threshold (`divergence_thresholds`) | a jump: sensor fault, wrong plan, the `divergence` demo |
| `twin_drift` (CUSUM) | S ← min(1.5·h, max(0, S + min(\|r\|, divergence threshold) − k)), one step per twin reading (5 s); raised when S > h, cleared when S < h/2 | a small residual that persists: fouling, a slow leak, a parameter (UA, COP) drifting, which never crosses the divergence threshold |

**Parameters** (`site3.drift_cusum` in `site.json`), all with the same rule
**k = ½ × divergence threshold, h = 12 × k**:

| Unit | Divergence threshold | Margin k | Threshold h | Normal twin error measured live (17 Nov, 30 min, 3 sims) |
|---|---|---|---|---|
| °C | 2.0 | 1.0 | 12 | median 0.54, p95 0.66, max 0.70 (tank layers, pipe supply/return, cold tank) |
| W | 25 | 12.5 | 150 | Q_drive median 1.6, max 6.4; Q_cold max 4.5; plan-change transients up to 115 W for 1–2 samples |
| L/min | 0.3 | 0.15 | 1.8 | pipe flow max 0.018 |
| ratio | 0.1 | 0.05 | 0.6 | duty 0, plan-change transients up to 0.38 for 1–2 samples |

Why these values:

* **Margin k above the normal error.** The twin is a model: it carries a steady error (0.5–0.7 °C
  on every temperature here). k is 1.4× the largest normal error seen in °C, 2× in W, 8× in L/min,
  so S stays at 0 in normal operation (5 min of the nominal simulator: no alert, tested in
  `gateway/tests/test_twin.py`).
* **h = 12 k gives readable delays.** Each step adds at most (divergence threshold − k) = k
  (residual clipped), so the fastest drift alarm takes 12 twin readings = **60 s**; a residual at
  75 % of the divergence threshold takes 24 readings = **2 min**, at 62.5 % **4 min**; under k,
  never. Slower than the divergence alert on purpose: the CUSUM watches what stays *under* it.
* **Clipping at the divergence threshold.** A plan change reaches the twin one sample after the
  real board (mirrored setpoint), giving 1–2 samples of up to 115 W / 0.38 duty. Unclipped, two
  of them would be a false drift; clipped they add at most 2k = h/6 (tested).
* **Clear at h/2, cap 1.5 h.** Hysteresis (no raise/clear flapping around h, like the Peltier
  gates), and a bounded recovery: back to the normal error (≈ 0.55 k in °C) a drift clears in
  ≈ 70 s from h and at most ≈ 2.5 min from the cap.

Demo: `python scripts\demo.py drift` biases the twin's hot tank by +1.2 °C (residual ≈ 1.75 °C,
under the 2 °C divergence threshold): `twin_drift` raised after ≈ 1.5 min, no divergence; then
the bias is removed and it clears. The dashboard (screen "Jumeau vs réel") draws S and h per
variable with the same function (`argogw.twin.cusum_step`).
