// node --test dashboard/tests/   (Node 20+, no npm install)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { createStore, Ring, typeLabel } = require("../store.js");

const p = (value, unit) => ({ value, unit });
const SITE = {
  project: "t",
  sites: [
    { id: "s1", name: "Node 1 - chaleur", simulated: false },
    { id: "s3", name: "Node 3 - jumeau", simulated: true },
  ],
  machines: [
    { id: "heater", site: "s1", type: "electric_heater", carrier_in: "elec", carrier_out: "heat",
      params: { P_nom_W: p(100, "W"), T_out_C: p(55, "degC") } },
    { id: "tank", site: "s1", type: "thermal_tank", carrier_in: "heat", carrier_out: "heat",
      params: { T_out_C: p(55, "degC") } },
    { id: "pump", site: "s1", type: "pump", carrier_in: null, carrier_out: null, params: {} },
    { id: "twin", site: "s3", type: "chiller_virtual", carrier_in: "heat", carrier_out: "cold", params: {} },
  ],
  links: [
    { id: "h_t", from: "heater", to: "tank", carrier: "heat", kind: "internal", ok: true, errors: [] },
    { id: "bad", from: "tank", to: "twin", carrier: "heat", kind: "pipe", virtual: true, ok: false, errors: ["lien 'bad': trop froid"] },
  ],
};
const ok = (T_C = 50, Power_W = 60) => ({ T_C, Power_W, Online: true, Simulated: false });
const snap = (t, machines) => ({ t, source: "sim", machines });
function fresh(opts = {}) {
  let now = 1_000_000;
  const store = createStore({ nowMs: () => now, ...opts });
  store.setSite(SITE);
  return { store, advance: (ms) => (now += ms) };
}

test("setSite builds machines in order and flags the simulated site", () => {
  const { store } = fresh();
  assert.deepEqual(store.order, ["heater", "tank", "pump", "twin"]);
  assert.equal(store.machines.twin.siteSimulated, true);
  assert.equal(store.machines.heater.siteSimulated, false);
  assert.equal(store.stateWord("heater"), "pas de données");
});

test("a nominal snapshot fills history and stays quiet", () => {
  const { store } = fresh();
  assert.ok(store.ingest(snap(100, { heater: ok(52, 70), tank: ok(51, 0), pump: ok(20, 0), twin: ok(5, 0) })));
  assert.equal(store.machines.heater.series.T_C.last, 52);
  assert.equal(store.machines.heater.series.Power_W.last, 70);
  assert.equal(store.toneOf("heater"), "");
  assert.equal(store.stateWord("heater"), "nominal");
  assert.equal(store.events.length, 1); // only the invalid link, logged once
  assert.match(store.events[0].text, /lien bad/);
  assert.equal(store.latestT, 100);
});

test("offline is a warning, logged once, and recovery is logged", () => {
  const { store } = fresh();
  store.ingest(snap(100, { heater: ok(), tank: ok(), pump: ok(), twin: ok() }));
  const n0 = store.events.length;
  store.ingest(snap(101, { heater: { ...ok(), Online: false }, tank: ok(), pump: ok(), twin: ok() }));
  assert.equal(store.toneOf("heater"), "warning");
  assert.equal(store.stateWord("heater"), "hors ligne");
  store.ingest(snap(102, { heater: { ...ok(), Online: false }, tank: ok(), pump: ok(), twin: ok() }));
  const offline = store.events.filter((e) => e.id === "heater" && /hors ligne/.test(e.text));
  assert.equal(offline.length, 1, "no repeat while the state does not change");
  assert.ok(store.events.length > n0);
  store.ingest(snap(103, { heater: ok(), tank: ok(), pump: ok(), twin: ok() }));
  assert.equal(store.toneOf("heater"), "");
  const back = store.events.find((e) => e.id === "heater" && /retour à la normale/.test(e.text));
  assert.ok(back && back.tone === "safe");
  assert.ok(store.events.some((e) => /lien h_t : rétabli/.test(e.text)));
});

test("overload above P_nom_W is a warning; machines without P_nom_W never overload", () => {
  const { store } = fresh();
  store.ingest(snap(100, { heater: ok(50, 130), tank: ok(50, 999), pump: ok(20, 999), twin: ok(5, 999) }));
  assert.equal(store.stateWord("heater"), "surcharge");
  assert.equal(store.toneOf("heater"), "warning");
  assert.equal(store.toneOf("pump"), "");
});

test("a temperature far from T_out_C is a caution; no T_out_C means no rule", () => {
  const { store } = fresh();
  store.ingest(snap(100, { heater: ok(50, 60), tank: ok(30, 0), pump: ok(-40, 0), twin: ok(200, 0) }));
  assert.equal(store.toneOf("tank"), "caution");
  assert.match(store.machines.tank.assess.reason, /consigne \(55 °C\)/);
  assert.equal(store.toneOf("pump"), "");
  assert.equal(store.toneOf("twin"), "");
});

test("rules can be tuned", () => {
  const { store } = fresh({ rules: { devC: 30 } });
  store.ingest(snap(100, { heater: ok(50, 60), tank: ok(30, 0), pump: ok(), twin: ok() }));
  assert.equal(store.toneOf("tank"), "");
});

test("a machine that stops reporting becomes silent (wall clock), then recovers", () => {
  const { store, advance } = fresh();
  store.ingest(snap(100, { heater: ok(), tank: ok(), pump: ok(), twin: ok() }));
  advance(6000);
  store.ingest(snap(106, { tank: ok(), pump: ok(), twin: ok() })); // heater missing
  assert.equal(store.isStale("heater"), true);
  assert.equal(store.stateWord("heater"), "silencieuse");
  assert.equal(store.toneOf("heater"), "caution");
  store.ingest(snap(107, { heater: ok(), tank: ok(), pump: ok(), twin: ok() }));
  assert.equal(store.stateWord("heater"), "nominal");
});

test("link status: invalid from the type check, down when an end is offline", () => {
  const { store } = fresh();
  store.ingest(snap(100, { heater: ok(), tank: ok(), pump: ok(), twin: ok() }));
  const [good, bad] = store.links;
  assert.equal(store.linkStatus(good), "up");
  assert.equal(store.linkStatus(bad), "invalid");
  store.ingest(snap(101, { heater: { ...ok(), Online: false }, tank: ok(), pump: ok(), twin: ok() }));
  assert.equal(store.linkStatus(good), "down");
  assert.match(store.events[0].text, /lien h_t coupé : heater est hors service/);
  assert.deepEqual(store.summary(), { machines: 4, online: 3, abnormal: 1, links: 2, linksUp: 0 });
});

test("atRisk: warnings before cautions, fallback when all is nominal", () => {
  const { store } = fresh();
  store.ingest(snap(100, { heater: ok(), tank: ok(), pump: ok(), twin: ok() }));
  assert.equal(store.atRisk("pump"), "pump");
  assert.equal(store.atRisk("nope"), "heater");
  store.ingest(snap(101, { heater: ok(), tank: ok(30, 0), pump: { ...ok(), Online: false }, twin: ok() }));
  assert.equal(store.atRisk("heater"), "pump");
});

test("bad payloads and unknown machines are ignored, not fatal", () => {
  const { store } = fresh();
  assert.equal(store.ingest(null), false);
  assert.equal(store.ingest({ t: "x", machines: {} }), false);
  assert.equal(store.ingest({ t: 1 }), false);
  store.ingest(snap(100, { ghost: ok(), heater: ok() }));
  assert.equal(store.counts.ignored, 4);
  assert.equal(store.machines.heater.series.T_C.last, 50);
});

test("Ring trims by message time and ignores out-of-order points", () => {
  const r = new Ring(10);
  r.push(0, 1); r.push(5, 2); r.push(20, 3); r.push(10, 9);
  assert.deepEqual(r.t, [20]);
  assert.equal(r.last, 3);
});

test("type labels fall back to a readable name", () => {
  assert.equal(typeLabel("pump"), "Pompe");
  assert.equal(typeLabel("heat_exchanger"), "heat exchanger");
});
