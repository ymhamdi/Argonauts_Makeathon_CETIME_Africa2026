/* ARGONAUTS dashboard data layer: /api/site + /api/telemetry -> per-machine state, history, link state and a
   plain-language event log. No DOM, no network: app.js feeds it, and tests/store.test.js runs it in Node. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ArgoStore = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const SERIES = ["T_C", "Power_W"];
  const CARRIER = { heat: "chaleur", cold: "froid", elec: "électricité" };
  const TYPE_LABEL = {
    electric_heater: "Résistance chauffante",
    thermal_tank: "Réservoir thermique",
    pump: "Pompe",
    teg: "Module TEG",
    chiller_peltier: "Groupe froid (Peltier)",
    chiller_virtual: "Groupe froid (jumeau)",
    chiller_absorption: "Groupe froid (absorption)",
  };
  const typeLabel = (t) => TYPE_LABEL[t] || String(t || "").replace(/_/g, " ");
  const carrierLabel = (c) => CARRIER[c] || "";
  const DEFAULT_RULES = {
    devC: 10, // |T - T_out_C| above this: off setpoint (caution)
    overload: 1.0, // Power_W above P_nom_W * overload: overload (warning)
    staleS: 5, // no telemetry for this long (wall clock): silent
  };

  /** History of [t, v] points, trimmed to the last `keepS` seconds of message time. */
  class Ring {
    constructor(keepS) {
      this.keepS = keepS;
      this.t = [];
      this.v = [];
    }
    push(t, v) {
      if (this.t.length && t < this.t[this.t.length - 1]) return; // out of order: ignore
      this.t.push(t);
      this.v.push(v);
      const cut = t - this.keepS;
      let i = 0;
      while (i < this.t.length && this.t[i] < cut) i++;
      if (i) {
        this.t.splice(0, i);
        this.v.splice(0, i);
      }
    }
    get last() {
      return this.v.length ? this.v[this.v.length - 1] : null;
    }
  }

  const isNum = (x) => typeof x === "number" && Number.isFinite(x);
  const pv = (m, name) => (m.params && m.params[name] && isNum(m.params[name].value) ? m.params[name].value : null);

  function createStore(opts = {}) {
    const keepS = opts.historyS || 900;
    const maxEvents = opts.maxEvents || 200;
    const nowMs = opts.nowMs || (() => Date.now());
    const rules = Object.assign({}, DEFAULT_RULES, opts.rules);
    const store = {
      loaded: false,
      project: "",
      sites: [],
      machines: {}, // id -> machine (see setSite)
      order: [], // ids in site.json order
      links: [], // from /api/site: {id, from, to, carrier, kind, virtual, ok, errors}
      events: [], // newest first: {t, id, text, tone}
      counts: { messages: 0, ignored: 0 },
      latestT: null,
      source: null, // "sim" while the telemetry is simulated by the server
    };
    const linkState = {}; // link id -> "up" | "down" | "invalid", to log changes only

    store.setSite = function (site) {
      store.project = site.project || "";
      store.sites = site.sites || [];
      store.links = site.links || [];
      store.machines = {};
      store.order = [];
      const simSite = Object.fromEntries(store.sites.map((s) => [s.id, !!s.simulated]));
      for (const m of site.machines || []) {
        const series = {};
        for (const s of SERIES) series[s] = new Ring(keepS);
        store.machines[m.id] = {
          id: m.id, site: m.site, type: m.type, carrier_in: m.carrier_in, carrier_out: m.carrier_out,
          params: m.params || {}, siteSimulated: !!simSite[m.site],
          tele: null, lastT: null, lastRx: null, series,
          assess: { tone: "", word: "pas de données", reason: "" }, seen: false,
        };
        store.order.push(m.id);
      }
      for (const k of Object.keys(linkState)) delete linkState[k];
      store.events = [];
      store.loaded = true;
    };

    store.siteName = (siteId) => {
      const s = store.sites.find((x) => x.id === siteId);
      return s ? s.name : siteId;
    };

    /** No telemetry for `staleS` seconds of wall-clock time (or none at all yet). */
    store.isStale = (id) => {
      const m = store.machines[id];
      return !m || m.lastRx === null || nowMs() - m.lastRx > rules.staleS * 1000;
    };

    function assess(m) {
      const tele = m.tele;
      if (!tele) return { tone: "", word: "pas de données", reason: "" };
      if (tele.Online === false) return { tone: "warning", word: "hors ligne", reason: "hors ligne" };
      if (store.isStale(m.id)) {
        const s = Math.round((nowMs() - m.lastRx) / 1000);
        return { tone: "caution", word: "silencieuse", reason: `plus de télémétrie depuis ${s} s` };
      }
      const pnom = pv(m, "P_nom_W");
      if (pnom !== null && pnom > 0 && isNum(tele.Power_W) && tele.Power_W > pnom * rules.overload) {
        return { tone: "warning", word: "surcharge", reason: `puissance ${tele.Power_W.toFixed(1)} W au-dessus de la puissance nominale (${pnom} W)` };
      }
      const tout = pv(m, "T_out_C");
      if (tout !== null && isNum(tele.T_C) && Math.abs(tele.T_C - tout) > rules.devC) {
        return { tone: "caution", word: "écart à la consigne", reason: `température ${tele.T_C.toFixed(1)} °C, écart de ${Math.abs(tele.T_C - tout).toFixed(0)} °C à la consigne (${tout} °C)` };
      }
      return { tone: "", word: "nominal", reason: "" };
    }

    function log(t, id, text, tone = "") {
      store.events.unshift({ t, id, text, tone });
      if (store.events.length > maxEvents) store.events.length = maxEvents;
    }

    /** Re-evaluate machines and links, log every change. Called after each snapshot and once per render
        (so a machine that stops reporting is noticed even though no snapshot arrives). */
    store.refresh = function () {
      const t = store.latestT !== null ? store.latestT : nowMs() / 1000;
      for (const id of store.order) {
        const m = store.machines[id];
        const prev = m.assess;
        const next = assess(m);
        m.assess = next;
        if (!m.tele) continue;
        if (!m.seen) {
          m.seen = true;
          if (next.tone) log(t, id, `${id} : ${next.reason}`, next.tone);
        } else if (prev.word !== next.word) {
          if (next.tone) log(t, id, `${id} : ${next.reason}`, next.tone);
          else if (prev.tone) log(t, id, `${id} : retour à la normale`, "safe");
        }
      }
      for (const l of store.links) {
        const st = store.linkStatus(l);
        const prev = linkState[l.id];
        linkState[l.id] = st;
        if (prev === undefined) {
          if (st !== "up") log(t, "", `lien ${l.id} : ${st === "invalid" ? (l.errors && l.errors[0]) || "incompatible" : "coupé"}`, "warning");
        } else if (prev !== st) {
          if (st === "up") log(t, "", `lien ${l.id} : rétabli`, "safe");
          else if (st === "invalid") log(t, "", `lien ${l.id} : ${(l.errors && l.errors[0]) || "incompatible"}`, "warning");
          else log(t, "", `lien ${l.id} coupé : ${store.linkCause(l)}`, "warning");
        }
      }
    };

    /** One /api/telemetry snapshot: {t, source, machines: {id: {T_C, Power_W, Online, Simulated}}}. */
    store.ingest = function (snap) {
      if (!snap || !isNum(snap.t) || typeof snap.machines !== "object" || snap.machines === null) {
        store.counts.ignored++;
        return false;
      }
      store.counts.messages++;
      store.source = snap.source || store.source;
      if (store.latestT === null || snap.t > store.latestT || snap.t < store.latestT - 600) store.latestT = snap.t;
      for (const [id, f] of Object.entries(snap.machines)) {
        const m = store.machines[id];
        if (!m) {
          store.counts.ignored++;
          continue;
        }
        m.tele = f || {};
        m.lastT = snap.t;
        m.lastRx = nowMs();
        if (isNum(f.T_C)) m.series.T_C.push(snap.t, f.T_C);
        if (isNum(f.Power_W)) m.series.Power_W.push(snap.t, f.Power_W);
      }
      store.refresh();
      return true;
    };

    /** "up" | "down" (an end is offline or silent) | "invalid" (rejected by the link type check). */
    store.linkStatus = (l) => {
      if (l.ok === false) return "invalid";
      for (const id of [l.from, l.to]) {
        const m = store.machines[id];
        if (m && m.tele && (m.tele.Online === false || store.isStale(id))) return "down";
      }
      return "up";
    };
    store.linkCause = (l) => {
      const down = [l.from, l.to].filter((id) => {
        const m = store.machines[id];
        return m && m.tele && (m.tele.Online === false || store.isStale(id));
      });
      return down.length ? `${down.join(" et ")} ${down.length > 1 ? "sont hors service" : "est hors service"}` : "cause inconnue";
    };

    store.toneOf = (id) => (store.machines[id] ? store.machines[id].assess.tone : "");
    store.stateWord = (id) => (store.machines[id] ? store.machines[id].assess.word : "");

    /** The machine the bottom strip follows: warnings first, then cautions; `fallback` when all is nominal. */
    store.atRisk = (fallback) => {
      const rank = { warning: 2, caution: 1 };
      let best = null;
      for (const id of store.order) {
        const r = rank[store.toneOf(id)] || 0;
        if (r > 0 && (!best || r > best.r)) best = { id, r };
      }
      if (best) return best.id;
      return store.machines[fallback] ? fallback : store.order[0] || null;
    };

    store.summary = () => {
      let online = 0, abnormal = 0, linksUp = 0;
      for (const id of store.order) {
        const m = store.machines[id];
        if (m.tele && m.tele.Online !== false && !store.isStale(id)) online++;
        if (m.assess.tone) abnormal++;
      }
      for (const l of store.links) if (store.linkStatus(l) === "up") linksUp++;
      return { machines: store.order.length, online, abnormal, links: store.links.length, linksUp };
    };

    return store;
  }

  return { createStore, typeLabel, carrierLabel, Ring, SERIES, CARRIER, DEFAULT_RULES };
});
