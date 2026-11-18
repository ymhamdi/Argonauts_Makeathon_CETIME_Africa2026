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
  assert.match(S.alertText({ type: "cutoff_tripped", machine: "heater_1" }), /Thermostat de sécurité ouvert/);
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

const full = {
  control: { T_max_mpc: 55 },
  hedera: { topic: "0.0.1", network: "testnet" },
  machines: {
    tank_hot_1: { site: "site1", type: "tank", variant: "hot_stratified" },
    tank_cold_1: { site: "site2", type: "tank", variant: "cold_mixed" },
    meter_out_1: { site: "site1", type: "pipe_meter" },
    meter_in_2: { site: "site2", type: "pipe_meter" },
    pump_2: { site: "site2", type: "pump" },
    twin_tank_hot_1: { site: "site3", type: "tank", variant: "hot_stratified", twin_of: "tank_hot_1" },
  },
};

test("units glued with a non-breaking space; small energies in Wh", () => {
  assert.strictEqual(S.fmt(53.44, "degC"), "53,4 °C");
  assert.strictEqual(S.fmt(0.72, "ratio"), "72 %");
  assert.strictEqual(S.energy(0.0034), "3,4 Wh");
  assert.strictEqual(S.energy(0.0234), "23 Wh");
  assert.strictEqual(S.energy(1.5), "1,50 kWh");
  assert.strictEqual(S.fmt(0.0034, "kWh"), "3,4 Wh");
  assert.strictEqual(S.power(198.4), "198 W");
  assert.strictEqual(S.pct(27.31, 1), "27,3 %");
  assert.strictEqual(S.energy(null), null);
});

test("human labels instead of code identifiers", () => {
  assert.strictEqual(S.machineLabel(full, "tank_hot_1"), "cuve chaude");
  assert.strictEqual(S.machineLabel(full, "pump_2"), "pompe 2");
  assert.strictEqual(S.machineLabel(full, "meter_out_1"), "compteur de départ");
  assert.strictEqual(S.machineLabel(full, "twin_tank_hot_1"), "cuve chaude (jumeau)");
  assert.strictEqual(S.quantityLabel(full, "tank_hot_1", "T_top"), "cuve chaude, haut");
  const t = S.alertText({ type: "twin_divergence", state: "raised", machine: "tank_hot_1", variable: "T_top", unit: "degC", measured: 50, simulated: 54, diff: 4, threshold: 2 }, full);
  assert.doesNotMatch(t, /tank_hot_1|T_top/);
  assert.strictEqual(S.alertTech({ machine: "tank_hot_1", variable: "T_top" }), "tank_hot_1.T_top");
  assert.strictEqual(S.VERDICT_FR.UNTOUCHED, "INTACT");
});

test("colour scales: heat never green, cold blue", () => {
  for (const t of [30, 45, 60]) {
    const h = +/hsl\((\d+)/.exec(S.heatColor(t))[1];
    assert.ok(h <= 40, `heat hue ${h} at ${t}`);
  }
  const c = +/hsl\((\d+)/.exec(S.coldColor(8))[1];
  assert.ok(c > 190 && c < 230);
  assert.strictEqual(S.heatColor(null), null);
});

test("timeline: plain French, newest first, grouped rejects and twin alerts, no identifiers", () => {
  const state = {
    now: 1_000_000,
    plans: [{ plan_id: "mpc-1", ts: 900_000, machines: { heater_1: { value: 0.56, state: "acceptée" }, chiller_1: { value: 0.19, state: "acceptée" } } }],
    batches: [
      { batch: "site1:840", site: "site1", period_start: 840, period_end: 900, state: "anchored", ts: 916_000, hedera: { seq: 7 } },
      { batch: "site2:840", site: "site2", period_start: 840, period_end: 900, state: "anchored", ts: 917_000, hedera: { seq: 8 } },
      { batch: "site3:840", site: "site3", period_start: 840, period_end: 900, state: "anchored", ts: 918_000 },
    ],
    settlements: [
      { id: "pipe_12:840", pipe: "pipe_12", status: "mismatch", period_start: 840, period_end: 900, loss_pct: 27.3, tolerance_pct: 10, e_sent_kwh: 0.0034, e_received_kwh: 0.0025 },
      { id: "pipe_13:840", pipe: "pipe_13", type: "settlement_sim", status: "ok", period_start: 840, period_end: 900 },
    ],
    alerts: [
      { type: "security_reject", reason: "bad_sig", kid: "esp32-01", site: "site1", ts: 950_000 },
      { type: "security_reject", reason: "bad_sig", kid: "esp32-01", site: "site1", ts: 951_000 },
      { type: "security_reject", reason: "replay", kid: "esp32-01", site: "site1", ts: 952_000 },
      { type: "twin_divergence", state: "raised", twin: "twin_tank_hot_1", machine: "tank_hot_1", variable: "T_top", unit: "degC", diff: 4.1, ts: 960_000 },
      { type: "twin_divergence", state: "raised", twin: "twin_tank_hot_1", machine: "tank_hot_1", variable: "T_upper", unit: "degC", diff: 3.9, ts: 960_500 },
    ],
    verify: {},
  };
  const ev = S.timeline(state, full, [{ ts: 990_000, site: "site2", to: "offline" }], 6);
  assert.deepStrictEqual(ev.map((e) => e.kind), ["site", "twin", "reject", "anchor", "settle", "plan"]);
  assert.match(ev[0].text, /site2 hors ligne/);
  assert.match(ev[1].text, /Jumeau ≠ réel : cuve chaude \(haut, milieu haut\), écart 4,1 °C/);
  assert.match(ev[2].text, /3 paquets rejetés \(site1\) : signature invalide ×2, rejeu/);
  assert.match(ev[3].text, /ancrée sur Hedera \(site1, site2\)/);
  assert.strictEqual(ev[3].link, "https://hashscan.io/testnet/topic/0.0.1");
  assert.match(ev[4].text, /ÉCART, perte 27,3 % > 10 %/);
  assert.match(ev[5].text, /Plan de l'IA appliqué : chauffage 56 %, Peltier 19 %/);
  for (const e of ev) assert.doesNotMatch(e.text, /tank_|T_top|pipe_1|settlement_sim|esp32/);
  assert.match(ev[2].tech, /esp32-01/);
});

test("site status: offline, local fallback, online", () => {
  const c = { machines: { a: { site: "site2" }, b: { site: "site2" } } };
  const st = (on, mode) => ({ machines: { a: { online: on }, b: { online: on } }, sites: { site2: { mode: { mode } } } });
  assert.strictEqual(S.siteStatus(st(false, "remote"), c, "site2"), "offline");
  assert.strictEqual(S.siteStatus(st(true, "local_fallback"), c, "site2"), "local");
  assert.strictEqual(S.siteStatus(st(true, "remote"), c, "site2"), "online");
  assert.strictEqual(S.siteStatus({ machines: {}, sites: {} }, c, "site2"), "unknown");
});

test("nearest sample within a tolerance", () => {
  const r = { t: [10, 20, 30], rows: [{ a: 1 }, { a: 2 }, { a: 3 }] };
  assert.deepStrictEqual(S.nearest(r, [9, 21, 50], (x) => x.a, 5), [1, 2, null]);
});

test("the planner's descaling alert in plain French, in the timeline, no identifiers", () => {
  const c = { machines: { chiller_1: { site: "site2", type: "chiller" } } };
  const a = { type: "descaling", state: "raised", severity: "warning", site: "site2", machine: "chiller_1", variable: "UA_drive",
    drop_pct: 18.2, threshold_pct: 15.0, cleanliness_factor: 0.818, ts: 1000 };
  const t = S.alertText(a, c);
  assert.match(t, /Encrassement probable de l'échangeur du groupe froid : efficacité 82 % de sa référence \(alerte sous 85 %\)/);
  assert.match(S.alertText({ ...a, state: "cleared", drop_pct: 3 }, c), /revenu près de sa référence/);
  assert.strictEqual(S.alertSource(a), "maintenance (IA)");
  assert.strictEqual(S.alertTone(a), "caution");
  const ev = S.timeline({ alerts: [a], plans: [], batches: [], settlements: [] }, c, [], 6);
  assert.strictEqual(ev[0].kind, "health");
  assert.doesNotMatch(ev[0].text, /chiller_1|UA_drive|descaling/);
  assert.match(ev[0].tech, /chiller_1\.UA_drive/);
});
