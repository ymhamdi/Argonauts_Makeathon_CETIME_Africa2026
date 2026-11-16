# Contract alignment: decision

**Decided 2026-11-16 (Youssef): Mayssam's contract v3 is the single source of truth.**
`contract/site.example.json` on `origin/mayssam/multi-node` (`b795ab6`) defines the hot tank with **3 layers** (`T_top`, `T_mid`, `T_bot`).

## Checked against the latest work (2026-11-16 17:53)

- **Ons:** new branch `origin/nouvelle-version` (`d845e05`, 17:26), folder `argonauts_aas_v3/`. Her `argonauts_aas/contract/site.json` there is **JSON-identical** to Mayssam's `contract/site.example.json`: version 3, the same 3 hot-tank layers, the same machine ids (`heater_1`, `tank_hot_1`, `pump_1`, `meter_out_1`, `ambient_1`, `chiller_1`, `tank_cold_1`, `pump_2`, `meter_in_2`, `ambient_2`, twins on site3). Her `contract_v3.py` describes itself as a reader of Mayssam's contract, with the gateway's config check as the reference. Her earlier `origin/ons` version (4 layers, 5 L tanks, 100 W heater, `chiller_2`/`tank_cold_2`, `teg_1`) is superseded.
- **Mayssam:** `origin/mayssam/multi-node` unchanged since `b795ab6` (11:34). Contract, UART frame (`docs/uart.md`, node-1 fields 6–8) and simulator (`security/tools/rig_model.py`) all use 3 layers.
- **This branch (`mhamdi/edge-ai`):** the planner reads the contract (`RigSpec.from_contract`), and its model is the 3-layer rig of `rig_model.py`. The code is unchanged from `5636cbb`.
- **Update (evening, after Mayssam's review):** the planner's model is now evaluated from `rig_model.Rig` itself, and the layer count comes from the contract (any N ≥ 2, checked against rig_model's). Contract v4 (4 layers `T_top`/`T_upper`/`T_lower`/`T_bot`, `T_max_mpc` 55) needs no planner code change if rig_model gets the same 4 layers; only the tests' layer names change.

## Still open (hardware facts, not contract conflicts)

These come from the hardware checklist Youssef received. They don't change the contract unless the measured values differ from it:
- The physical cold reservoir behind `tank_cold_1` and its real volume (contract: 1 L, cold_mixed, one probe).
- Measured hot-tank volume (contract: 2 L), heater rating (contract: 300 W) and pump flow (contract: `flow_max` 2 L/min).
- Flowmeter low-flow range. If it is a YF-S201 (about 1 L/min minimum), pump_1 duties below 0.5 read unreliably, and the planner's `pump1_candidates` (`edge_ai/settings/planner.json`, currently including 0.3) should be restricted.
- TEG and vibration (ADXL345): not in contract v3. In or out of scope is Mayssam's call.
- `chiller_1.T_drive`: its own UART field. If no dedicated probe is fitted, it equals the mean of `meter_in_2`'s supply and return, as in the simulator (`rig_model.Rig.step`).
