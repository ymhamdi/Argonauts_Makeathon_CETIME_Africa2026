/* ARGONAUTS dashboard: data helpers, no DOM (tested by dashboard/tests/store.test.js).
   French wording for every state the backend sends; nothing here invents a value:
   a missing input gives null, and the page shows "en attente de données". */
(function (root) {
  "use strict";

  const WAIT = "en attente de données";

  const UNIT = { degC: "°C", W: "W", "L/min": "L/min", ratio: "%", bool: "", V: "V", "m/s2": "m/s²", kWh: "kWh" };

  const VAR_FR = {
    T_top: "haut", T_upper: "milieu haut", T_lower: "milieu bas", T_bot: "bas", T_cold: "eau froide",
    T_amb: "ambiante", T_supply: "aller", T_return: "retour", T_drive: "entrée chiller",
    P_heater: "chauffage", P_pump: "pompe", P_peltier: "module Peltier", Q_drive: "chaleur reçue",
    Q_cold: "froid produit", COP_used: "COP utilisé", duty: "consigne", flow: "débit", flow_rate: "débit",
    cutoff_tripped: "thermostat ouvert", vib_rms: "vibration", V_teg: "tension TEG",
  };

  const MODE_FR = {
    remote: { text: "pilotage distant", tone: "ok" },
    local_fallback: { text: "secours local (contrôleur perdu)", tone: "caution" },
    boot_safe: { text: "démarrage sûr", tone: "muted" },
  };

  const STATE_FR = {
    pending: { text: "en attente Hedera", tone: "muted" },
    retrying: { text: "nouvel essai (file d'attente)", tone: "caution" },
    anchored: { text: "ancré sur Hedera", tone: "ok" },
    flagged: { text: "signalé : jamais ancré", tone: "warning" },
    unmetered: { text: "non mesuré", tone: "muted" },
    warming_up: { text: "préchauffage", tone: "muted" },
  };

  const SETTLE_FR = {
    ok: { text: "conforme", tone: "ok" },
    mismatch: { text: "ÉCART", tone: "warning" },
    unmetered: { text: "non mesuré (débit sous la plage du débitmètre)", tone: "muted" },
    warming_up: { text: "préchauffage (carte en démarrage sûr)", tone: "muted" },
  };

  const REJECT_FR = {
    malformed: "paquet mal formé", unknown_kid: "clé inconnue", bad_sig: "signature invalide",
    kid_mismatch: "clé différente de l'appareil", machine_not_allowed: "machine non autorisée pour cette clé",
    subject_mismatch: "sujet différent du contenu", source_mismatch: "source falsifiée (simulé / mesuré)",
    bad_values: "valeurs hors contrat", replay: "rejeu (numéro de séquence déjà vu)",
    clock_skew: "horloge décalée", late: "période déjà close",
  };

  const nf = (d) => new Intl.NumberFormat("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d });
  const NF = [0, 1, 2, 3, 4].map(nf);

  function isNum(v) {
    return typeof v === "number" && isFinite(v);
  }

  /** "53,4 °C", "72 %" (ratio), "oui"/"non" (bool), null if no value. */
  function fmt(v, unit, digits) {
    if (v === null || v === undefined) return null;
    if (typeof v === "boolean" || unit === "bool") return v ? "oui" : "non";
    if (!isNum(v)) return null;
    if (unit === "ratio") return NF[0].format(v * 100) + " %";
    const d = digits !== undefined ? digits : unit === "W" ? 0 : unit === "kWh" ? 4 : unit === "V" ? 2 : 1;
    const u = UNIT[unit] !== undefined ? UNIT[unit] : unit || "";
    return NF[Math.min(4, d)].format(v) + (u ? " " + u : "");
  }

  function num(v, d) {
    return isNum(v) ? NF[Math.min(4, d === undefined ? 1 : d)].format(v) : null;
  }

  function time(ms) {
    if (!isNum(ms)) return "--:--:--";
    const t = new Date(ms);
    return t.toLocaleTimeString("fr-FR", { hour12: false });
  }

  function period(s) {
    if (!isNum(s)) return "?";
    return new Date(s * 1000).toLocaleTimeString("fr-FR", { hour12: false, hour: "2-digit", minute: "2-digit" });
  }

  function ago(ms, now) {
    if (!isNum(ms)) return null;
    const s = Math.max(0, Math.round((now - ms) / 1000));
    if (s < 60) return "il y a " + s + " s";
    if (s < 3600) return "il y a " + Math.floor(s / 60) + " min";
    return "il y a " + Math.floor(s / 3600) + " h";
  }

  function varLabel(name) {
    return VAR_FR[name] || name;
  }

  /** Mean of the variables present, null if none. */
  function mean(values, names) {
    const xs = names.map((n) => values && values[n]).filter(isNum);
    return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
  }

  /** Indicative state of charge (0..1) from the tank layers and contract bounds:
      hot: mean of the 4 layers between T_in_min (0 %) and T_max_mpc (100 %);
      cold: T_cold between T_in_max (0 %) and T_min (100 %). null without data. */
  function soc(machine, values, contract) {
    if (!machine || !values) return null;
    const p = machine.params || {};
    if (machine.variant === "hot_stratified") {
      const m = mean(values, ["T_top", "T_upper", "T_lower", "T_bot"]);
      const lo = p.T_in_min, hi = (contract.control || {}).T_max_mpc || p.T_max;
      if (m === null || !isNum(lo) || !isNum(hi) || hi <= lo) return null;
      return Math.max(0, Math.min(1, (m - lo) / (hi - lo)));
    }
    if (machine.variant === "cold_mixed") {
      const t = values.T_cold, lo = p.T_in_max, hi = p.T_min;
      if (!isNum(t) || !isNum(lo) || !isNum(hi) || lo <= hi) return null;
      return Math.max(0, Math.min(1, (lo - t) / (lo - hi)));
    }
    return null;
  }

  /** Heat carried by a pipe meter, from its signed values: flow/60 * rho * c_p * (T_supply - T_return), W. */
  function pipeHeat(meter, values) {
    if (!meter || !values) return null;
    const { flow, T_supply, T_return } = values;
    const p = meter.params || {};
    if (![flow, T_supply, T_return, p.c_p, p.rho].every(isNum)) return null;
    return (flow / 60) * p.rho * p.c_p * (T_supply - T_return);
  }

  function lossPct(s) {
    return s && isNum(s.loss_pct) ? s.loss_pct : null;
  }

  function settleTone(s) {
    return ((s && SETTLE_FR[s.status]) || { tone: "muted" }).tone;
  }

  /** One French sentence per alert (all alert types of the feed plus dashboard-side ones). */
  function alertText(a, contract) {
    const unit = (u) => (UNIT[u] !== undefined ? UNIT[u] : u || "");
    switch (a.type) {
      case "settlement_mismatch":
        return (
          `Règlement ${a.pipe} : perte ${num(a.loss_pct, 1)} % hors tolérance (max ${num(a.tolerance_pct, 1)} %)` +
          ` (envoyé ${num(a.e_sent_kwh, 4)} kWh, reçu ${num(a.e_received_kwh, 4)} kWh)` +
          (a.settlement_type === "settlement_sim" ? " — vue jumeau" : "")
        );
      case "twin_divergence": {
        const q = (v, d) => fmt(v, a.unit, a.unit === "ratio" ? 0 : d);
        return a.state === "cleared"
          ? `Jumeau de nouveau aligné : ${a.machine}.${a.variable} (écart ${q(Math.abs(a.diff), 2)} ≤ ${q(a.threshold, 1)})`
          : `Jumeau ≠ réel : ${a.machine}.${a.variable} mesuré ${q(a.measured, 2)}, jumeau ${q(a.simulated, 2)} (écart ${q(Math.abs(a.diff), 2)} > seuil ${q(a.threshold, 1)})`;
      }
      case "twin_drift":
        return a.state === "cleared"
          ? `Dérive du jumeau terminée : ${a.machine}.${a.variable} (CUSUM revenu à ${num(a.cusum, 2)})`
          : `Dérive lente du jumeau : ${a.machine}.${a.variable}, écart persistant ${num(Math.abs(a.diff), 2)} ${unit(a.unit)} (sous le seuil de divergence), CUSUM ${num(a.cusum, 1)} > ${num(a.threshold, 1)}`;
      case "security_reject":
        return `Paquet rejeté (${a.kid || "clé illisible"}) : ${REJECT_FR[a.reason] || a.reason}`;
      case "cutoff_tripped":
        return a.state === "cleared"
          ? `Thermostat KSD301 refermé : chauffage ${a.machine} de nouveau alimenté`
          : `Thermostat KSD301 ouvert : chauffage ${a.machine} coupé (sécurité matérielle)`;
      case "config_rejected":
        return `Configuration refusée${a.file ? " (" + a.file.split(/[\\/]/).pop() + ")" : ""} : ${(a.reasons || [])[0] || "voir le terminal"}`;
      default:
        return a.reason || a.type;
    }
  }

  function alertTone(a) {
    if (a.state === "cleared") return "muted";
    if (a.severity === "critical") return "warning";
    if (a.severity === "info") return "muted";
    return "caution";
  }

  function alertSource(a) {
    if (a.type === "security_reject") return "sécurité";
    if (a.type === "settlement_mismatch") return "règlement";
    if (a.type === "twin_divergence" || a.type === "twin_drift") return "jumeau";
    if (a.type === "cutoff_tripped") return "sécurité matérielle";
    if (a.type === "config_rejected") return "contrat";
    return a.type;
  }

  /** Online machines of a site: {on, total, known}. */
  function siteOnline(state, contract, site) {
    let on = 0, total = 0, known = 0;
    for (const [m, info] of Object.entries(contract.machines)) {
      if (info.site !== site) continue;
      total++;
      const x = state.machines[m];
      if (x && x.online !== null && x.online !== undefined) known++;
      if (x && x.online) on++;
    }
    return { on, total, known };
  }

  /** Value of a variable for display, following shared sensors (pump_1.flow_rate = meter_out_1.flow). */
  function value(state, contract, machine, variable) {
    const info = contract.machines[machine];
    const shared = info && info.shared && info.shared[variable];
    if (shared) {
      const [m, v] = shared.split(".");
      const x = state.machines[m] && state.machines[m].latest;
      return { v: x ? x.values[v] : undefined, from: m, ts: x && x.ts };
    }
    const x = state.machines[machine] && state.machines[machine].latest;
    return { v: x ? x.values[variable] : undefined, from: null, ts: x && x.ts };
  }

  /** Append chart points to a ring {t: [s], rows: [values]} keeping `keepS` seconds. */
  function pushPoint(ring, tsMs, values, keepS) {
    const t = tsMs / 1000;
    if (ring.t.length && t < ring.t[ring.t.length - 1]) {
      let i = ring.t.length;
      while (i > 0 && ring.t[i - 1] > t) i--;
      ring.t.splice(i, 0, t);
      ring.rows.splice(i, 0, values);
    } else {
      ring.t.push(t);
      ring.rows.push(values);
    }
    const from = ring.t[ring.t.length - 1] - keepS;
    let k = 0;
    while (k < ring.t.length && ring.t[k] < from) k++;
    if (k) {
      ring.t.splice(0, k);
      ring.rows.splice(0, k);
    }
  }

  function column(ring, name, scale) {
    return ring.rows.map((r) => (r && isNum(r[name]) ? r[name] * (scale || 1) : null));
  }

  function hashscanTopic(contract) {
    const h = contract.hedera || {};
    return h.topic ? `https://hashscan.io/${h.network || "testnet"}/topic/${h.topic}` : null;
  }

  const api = {
    WAIT, UNIT, VAR_FR, MODE_FR, STATE_FR, SETTLE_FR, REJECT_FR, isNum, fmt, num, time, period, ago, varLabel,
    mean, soc, pipeHeat, lossPct, settleTone, alertText, alertTone, alertSource, siteOnline, value, pushPoint,
    column, hashscanTopic,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.ArgoStore = api;
})(typeof window !== "undefined" ? window : globalThis);
