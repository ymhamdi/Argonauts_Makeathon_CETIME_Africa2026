// node --test dashboard/tests/store.test.js  (also run by dashboard/tests/test_store_js.py when node is installed)
const test = require("node:test");
const assert = require("node:assert");
const S = require("../web/store.js");

const contract = {
  control: { T_max_mpc: 55 },
  machines: {
    tank_hot_1: { site: "site1", variant: "hot_stratified", params: { T_in_min: 40, T_max: 60 } },
    tank_cold_1: { site: "site2", variant: "cold_mixed", params: { T_in_max: 18, T_min: 5 } },
    meter_out_1: { site: "site1", params: { c_p: 4186, rho: 1.0 } },
    pump_1: { site: "site1", shared: { flow_rate: "meter_out_1.flow" } },
    twin_heater_1: { site: "site3" },
  },
};

test("numbers in French, ratio as %, missing value is null", () => {
  assert.strictEqual(S.fmt(53.44, "degC").replace(/\s/g, " "), "53,4 °C");
  assert.strictEqual(S.fmt(0.72, "ratio").replace(/\s/g, " "), "72 %");
  assert.strictEqual(S.fmt(true, "bool"), "oui");
  assert.strictEqual(S.fmt(null, "W"), null);
  assert.strictEqual(S.fmt(undefined, "W"), null);
  assert.strictEqual(S.fmt(NaN, "W"), null);
});

test("SOC from the contract bounds, null without data", () => {
  const hot = S.soc(contract.machines.tank_hot_1, { T_top: 55, T_upper: 50, T_lower: 45, T_bot: 40 }, contract);
  assert.ok(Math.abs(hot - 0.5) < 1e-9);
  assert.strictEqual(S.soc(contract.machines.tank_hot_1, { T_top: 70, T_upper: 70, T_lower: 70, T_bot: 70 }, contract), 1);
  assert.strictEqual(S.soc(contract.machines.tank_hot_1, {}, contract), null);
  assert.ok(Math.abs(S.soc(contract.machines.tank_cold_1, { T_cold: 11.5 }, contract) - 0.5) < 1e-9);
});

test("pipe heat from signed meter values", () => {
  const q = S.pipeHeat(contract.machines.meter_out_1, { flow: 1.2, T_supply: 51, T_return: 49 });
  assert.ok(Math.abs(q - (1.2 / 60) * 4186 * 2) < 1e-9);
  assert.strictEqual(S.pipeHeat(contract.machines.meter_out_1, { flow: 1.2 }), null);
});

test("shared sensor values come from the source machine", () => {
  const state = { machines: { meter_out_1: { latest: { values: { flow: 1.2 }, ts: 5 } }, pump_1: { latest: { values: {} } } } };
  const v = S.value(state, contract, "pump_1", "flow_rate");
  assert.strictEqual(v.v, 1.2);
  assert.strictEqual(v.from, "meter_out_1");
});

test("alerts in French", () => {
  assert.match(S.alertText({ type: "security_reject", kid: "esp32-01", reason: "bad_sig" }), /signature invalide/);
  assert.match(S.alertText({ type: "settlement_mismatch", pipe: "pipe_12", loss_pct: 23.6, tolerance_pct: 10 }), /hors tolérance/);
  const t = S.alertText({ type: "twin_divergence", state: "raised", machine: "heater_1", variable: "duty", unit: "ratio", measured: 0.5, simulated: 0.7, diff: 0.2, threshold: 0.1 });
  assert.match(t.replace(/\s/g, " "), /20 % > seuil 10 %/);
  assert.match(S.alertText({ type: "cutoff_tripped", machine: "heater_1" }), /KSD301 ouvert/);
  assert.strictEqual(S.alertTone({ severity: "critical" }), "warning");
  assert.strictEqual(S.alertTone({ state: "cleared", severity: "warning" }), "muted");
});

test("chart ring stays sorted and bounded", () => {
  const r = { t: [], rows: [] };
  S.pushPoint(r, 10_000, { a: 1 }, 60);
  S.pushPoint(r, 20_000, { a: 2 }, 60);
  S.pushPoint(r, 15_000, { a: 9 }, 60); // late packet after a network cut
  assert.deepStrictEqual(r.t, [10, 15, 20]);
  S.pushPoint(r, 100_000, { a: 3 }, 60);
  assert.deepStrictEqual(r.t, [100]);
  assert.deepStrictEqual(S.column({ t: [1, 2], rows: [{ a: 0.5 }, {}] }, "a", 100), [50, null]);
});
