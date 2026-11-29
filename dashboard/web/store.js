/* ARGONAUTS dashboard: data helpers, no DOM (tested by dashboard/tests/store.test.js).
   French wording for every state the backend sends; nothing here invents a value:
   a missing input gives null, and the page shows "en attente de données".
   Units are always joined to their number by a non-breaking space (NB). */
(function (root) {
  "use strict";

  const WAIT = "en attente de données";
  const NB = " ";

  const UNIT = { degC: "°C", W: "W", "L/min": "L/min", ratio: "%", bool: "", V: "V", "m/s2": "m/s²", kWh: "kWh" };

  const VAR_FR = {
    T_top: "haut", T_upper: "milieu haut", T_lower: "milieu bas", T_bot: "bas", T_cold: "eau froide",
    T_amb: "ambiante", T_supply: "aller", T_return: "retour", T_drive: "entrée chiller",
    P_heater: "puissance", P_pump: "puissance", P_peltier: "module Peltier", Q_drive: "chaleur reçue",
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
    ok: { text: "conforme", tone: "ok", short: "conforme" },
    mismatch: { text: "ÉCART", tone: "warning", short: "écart" },
    unmetered: { text: "non mesuré (débit sous la plage du débitmètre)", tone: "muted", short: "non mesuré" },
    warming_up: { text: "démarrage (carte en démarrage sûr)", tone: "start", short: "démarrage" },
  };

  /** security/verify.py verdicts, in French on every screen. */
  const VERDICT_FR = { UNTOUCHED: "INTACT", TAMPERED: "FALSIFIÉ" };

  const REJECT_FR = {
    malformed: "paquet mal formé", unknown_kid: "clé inconnue", bad_sig: "signature invalide",
    kid_mismatch: "clé différente de l'appareil", machine_not_allowed: "machine non autorisée pour cette clé",
    subject_mismatch: "sujet différent du contenu", source_mismatch: "source falsifiée (simulé / mesuré)",
    bad_values: "valeurs hors contrat", replay: "rejeu (numéro de séquence déjà vu)",
    clock_skew: "horloge décalée", late: "période déjà close",
  };
  /** Short reject reasons for one-line sentences. */
  const REJECT_SHORT = {
    bad_sig: "signature invalide", replay: "rejeu", unknown_kid: "clé inconnue", malformed: "mal formé",
    kid_mismatch: "mauvaise clé", machine_not_allowed: "machine interdite", subject_mismatch: "sujet faux",
    source_mismatch: "source falsifiée", bad_values: "hors contrat", clock_skew: "horloge décalée", late: "en retard",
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
    if (unit === "ratio") return NF[0].format(v * 100) + NB + "%";
    if (unit === "kWh") return energy(v);
    const d = digits !== undefined ? digits : unit === "W" ? 0 : unit === "V" ? 2 : 1;
    const u = UNIT[unit] !== undefined ? UNIT[unit] : unit || "";
    return NF[Math.min(4, d)].format(v) + (u ? NB + u : "");
  }

  function num(v, d) {
    return isNum(v) ? NF[Math.min(4, d === undefined ? 1 : d)].format(v) : null;
  }

  /** "27,3 %" from a percentage (not a ratio). */
  function pct(v, d) {
    return isNum(v) ? NF[Math.min(4, d === undefined ? 1 : d)].format(v) + NB + "%" : null;
  }

  /** Energies: small ones in Wh ("3,4 Wh", not "0,0034 kWh"), from 1 kWh on in kWh. */
  function energy(kwh) {
    if (!isNum(kwh)) return null;
    const wh = kwh * 1000;
    if (Math.abs(wh) >= 1000) return NF[2].format(kwh) + NB + "kWh";
    return NF[Math.abs(wh) < 10 ? 1 : 0].format(wh) + NB + "Wh";
  }

  /** Powers: "198 W", from 1 kW on "1,25 kW". */
  function power(w) {
    if (!isNum(w)) return null;
    if (Math.abs(w) >= 1000) return NF[2].format(w / 1000) + NB + "kW";
    return NF[0].format(w) + NB + "W";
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
    if (s < 60) return "il y a" + NB + s + NB + "s";
    if (s < 3600) return "il y a" + NB + Math.floor(s / 60) + NB + "min";
    return "il y a" + NB + Math.floor(s / 3600) + NB + "h";
  }

  function varLabel(name) {
    return VAR_FR[name] || name;
  }

  /** Human name of a machine, from its contract type ("cuve chaude", "pompe 2", ...). */
  function machineLabel(contract, m) {
    const i = (contract && contract.machines && contract.machines[m]) || {};
    const n = (String(m).match(/(\d+)$/) || [])[1] || "";
    let s;
    switch (i.type) {
      case "heater": s = "chauffage"; break;
      case "tank": s = i.variant === "cold_mixed" ? "cuve froide" : "cuve chaude"; break;
      case "pump": s = "pompe " + n; break;
      case "chiller": s = "groupe froid"; break;
      case "pipe_meter": s = /out/.test(m) ? "compteur de départ" : "compteur d'arrivée"; break;
      case "ambient": s = "air ambiant"; break;
      case "teg": s = "module TEG"; break;
      default: s = String(m);
    }
    return i.twin_of || (i.site === "site3" && i.type === "pipe_meter") ? s + " (jumeau)" : s;
  }

  /** "cuve chaude, haut" for tank_hot_1.T_top: what a person reads instead of the id. */
  function quantityLabel(contract, m, v) {
    const base = machineLabel(contract, m).replace(" (jumeau)", "");
    return v ? base + ", " + varLabel(v) : base;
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

  /** Heat scale for the hot tank: light orange (30 °C) to deep red (60 °C), never green. */
  function heatColor(t) {
    if (!isNum(t)) return null;
    const x = Math.max(0, Math.min(1, (t - 30) / 30));
    return `hsl(${Math.round(36 - 34 * x)}, ${Math.round(88 - 10 * x)}%, ${Math.round(70 - 26 * x)}%)`;
  }

  /** Blue scale for the cold tank: deep blue (4 °C, cold = charged) to pale blue (20 °C). */
  function coldColor(t) {
    if (!isNum(t)) return null;
    const x = Math.max(0, Math.min(1, (t - 4) / 16));
    return `hsl(${Math.round(214 - 6 * x)}, ${Math.round(75 - 25 * x)}%, ${Math.round(38 + 38 * x)}%)`;
  }

  function lossPct(s) {
    return s && isNum(s.loss_pct) ? s.loss_pct : null;
  }

  function settleTone(s) {
    return ((s && SETTLE_FR[s.status]) || { tone: "muted" }).tone;
  }

  /** The technical id behind an alert ("tank_hot_1.T_top"), for tooltips and the Alertes screen. */
  function alertTech(a) {
    if (a.machine && a.variable) return `${a.machine}.${a.variable}`;
    if (a.type === "security_reject") return [a.kid, a.subject].filter(Boolean).join(" · ");
    if (a.type === "settlement_mismatch") return [a.pipe, a.settlement, a.settlement_type].filter(Boolean).join(" · ");
    return a.machine || a.file || a.type || "";
  }

  /** One French sentence per alert, with human labels only (the id is in alertTech). */
  function alertText(a, contract) {
    const unit = (u) => (UNIT[u] !== undefined ? UNIT[u] : u || "");
    const what = a.machine ? quantityLabel(contract, a.machine, a.variable) : "";
    switch (a.type) {
      case "settlement_mismatch":
        return (
          `Règlement ${a.pipe === "pipe_12" ? "du tuyau 1→2" : a.pipe === "pipe_13" ? "du tuyau virtuel" : a.pipe || ""} : perte ${pct(a.loss_pct, 1)} hors tolérance (max ${pct(a.tolerance_pct, 1)})` +
          ` (envoyé ${energy(a.e_sent_kwh)}, reçu ${energy(a.e_received_kwh)})` +
          (a.settlement_type === "settlement_sim" ? " — vue jumeau" : "")
        );
      case "twin_divergence": {
        const q = (v, d) => fmt(v, a.unit, a.unit === "ratio" ? 0 : d);
        return a.state === "cleared"
          ? `Jumeau de nouveau aligné : ${what} (écart ${q(Math.abs(a.diff), 2)} ≤ ${q(a.threshold, 1)})`
          : `Jumeau ≠ réel : ${what} mesuré ${q(a.measured, 2)}, jumeau ${q(a.simulated, 2)} (écart ${q(Math.abs(a.diff), 2)} > seuil ${q(a.threshold, 1)})`;
      }
      case "twin_drift":
        return a.state === "cleared"
          ? `Dérive du jumeau terminée : ${what} (CUSUM revenu à ${num(a.cusum, 2)})`
          : `Dérive lente du jumeau : ${what}, écart persistant ${num(Math.abs(a.diff), 2)}${NB}${unit(a.unit)} (sous le seuil de divergence), CUSUM ${num(a.cusum, 1)} > ${num(a.threshold, 1)}`;
      case "security_reject":
        return `Paquet rejeté par la passerelle${a.site ? " (" + a.site + ")" : ""} : ${REJECT_FR[a.reason] || a.reason}`;
      case "cutoff_tripped":
        return a.state === "cleared"
          ? `Thermostat de sécurité refermé : chauffage de nouveau alimenté`
          : `Thermostat de sécurité ouvert : chauffage coupé (sécurité matérielle)`;
      case "descaling": {
        const w = a.machine ? machineLabel(contract, a.machine) : "groupe froid";
        return a.state === "cleared"
          ? `Échangeur du ${w} revenu près de sa référence (efficacité ${pct(100 - (a.drop_pct || 0), 0)})`
          : `Encrassement probable de l'échangeur du ${w} : efficacité ${pct(100 - a.drop_pct, 0)} de sa référence (alerte sous ${pct(100 - a.threshold_pct, 0)}), à détartrer`;
      }
      case "config_rejected":
        return `Configuration refusée${a.file ? " (" + a.file.split(/[\\/]/).pop() + ")" : ""} : ${(a.reasons || [])[0] || "voir le terminal"}`;
      case "leak_detected":
        return a.state === "cleared"
          ? `Fuite résorbée : le nœud ${(a.site || "site1").replace("site", "")} repart de lui-même`
          : `Fuite détectée au nœud ${(a.site || "site1").replace("site", "")} (bac anti-fuite) : arrêt de sécurité, pompe et chauffage coupés`;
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
    if (a.type === "cutoff_tripped" || a.type === "leak_detected") return "sécurité matérielle";
    if (a.type === "config_rejected") return "contrat";
    if (a.type === "descaling") return "maintenance (IA)";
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

  /** Last reception time of any machine of a site (ms), or null. */
  function siteLastSeen(state, contract, site) {
    let best = null;
    for (const [m, i] of Object.entries(contract.machines)) {
      if (i.site !== site) continue;
      const lt = state.machines[m] && state.machines[m].latest;
      if (lt && (best === null || lt.rx > best)) best = lt.rx;
    }
    return best;
  }

  /** "online" | "offline" | "local" | "unknown" for a site (map outline, timeline transitions). */
  function siteStatus(state, contract, site) {
    const o = siteOnline(state, contract, site);
    if (!o.known) return "unknown";
    if (o.on === 0) return "offline";
    const md = ((state.sites[site] || {}).mode || {}).mode;
    if (md === "local_fallback") return "local";
    return "online";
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

  const ACT_FR = { heater_1: "chauffage", pump_1: "pompe 1", chiller_1: "Peltier", pump_2: "pompe 2" };

  /** "Ce que fait ARGONAUTS": the last n things the system did, newest first, in plain
      French without code identifiers (the id is in `tech`, shown in the tooltip).
      kind: plan | anchor | settle | twin | reject | site | safety | config | tamper.
      siteEvents: transitions observed by the page ({ts, site, to: online|offline|local}). */
  function timeline(state, contract, siteEvents, n) {
    const ev = [];
    const topic = hashscanTopic(contract);
    // plans of the AI
    for (const p of state.plans || []) {
      const ms = Object.entries(p.machines || {});
      if (!ms.length) continue;
      const refused = ms.filter(([, x]) => x.state === "refusée").length;
      const acc = ms.filter(([, x]) => x.state === "acceptée").length;
      const duties = ["heater_1", "chiller_1"].filter((m) => p.machines[m]).map((m) => `${ACT_FR[m]} ${fmt(p.machines[m].value, "ratio")}`).join(", ");
      ev.push({
        ts: p.ts, kind: "plan", tone: refused ? "warning" : acc ? "ai" : "muted",
        text: refused ? `Plan de l'IA refusé en partie par le gardien de consignes` : acc ? `Plan de l'IA appliqué : ${duties}` : `Plan de l'IA envoyé : ${duties}`,
        tech: p.plan_id,
      });
    }
    // anchored periods (real sites), one line per period
    const per = {};
    for (const b of state.batches || []) {
      if (b.site === "site3" || !b.state || !isNum(b.period_start)) continue;
      (per[b.period_start] = per[b.period_start] || []).push(b);
    }
    for (const [ps, bs] of Object.entries(per)) {
      const anchored = bs.filter((b) => b.state === "anchored");
      const flagged = bs.filter((b) => b.state === "flagged");
      if (flagged.length) {
        ev.push({ ts: Math.max(...flagged.map((b) => b.ts || (b.period_end || +ps + 60) * 1000)), kind: "anchor", tone: "warning",
          text: `Période ${period(+ps)} signalée : jamais ancrée (${flagged.map((b) => b.site).join(", ")})`, tech: flagged.map((b) => b.batch).join(" · ") });
      }
      if (anchored.length) {
        const v = (state.verify || {})[anchored[0].batch];
        ev.push({
          ts: Math.max(...anchored.map((b) => b.ts || (b.period_end || +ps + 60) * 1000)), kind: "anchor", tone: "proof",
          text: `Période ${period(+ps)} ancrée sur Hedera (${anchored.map((b) => b.site).sort().join(", ")})`,
          link: (v && v.hashscan) || topic, linkText: "HashScan",
          tech: anchored.map((b) => `${b.batch} #${(b.hedera || {}).seq}`).join(" · "),
        });
      }
    }
    // real settlements of the physical pipe
    for (const s of state.settlements || []) {
      if (s.type === "settlement_sim" || s.pipe !== "pipe_12" || !s.status) continue;
      const ts = (isNum(s.period_end) ? s.period_end : (s.period_start || 0) + 60) * 1000 + 1;
      const tech = `${s.id} · envoyé ${energy(s.e_sent_kwh)} · reçu ${energy(s.e_received_kwh)}`;
      if (s.status === "ok") ev.push({ ts, kind: "settle", tone: "ok", text: `Règlement ${period(s.period_start)} conforme : perte ${pct(s.loss_pct, 1)}`, tech });
      else if (s.status === "mismatch") ev.push({ ts, kind: "settle", tone: "warning", text: `Règlement ${period(s.period_start)} : ÉCART, perte ${pct(s.loss_pct, 1)} > ${pct(s.tolerance_pct, 0)}`, tech });
      else if (s.status === "unmetered") ev.push({ ts, kind: "settle", tone: "muted", text: `Règlement ${period(s.period_start)} non mesuré (débit trop faible)`, tech });
      else ev.push({ ts, kind: "settle", tone: "muted", text: `Règlement ${period(s.period_start)} : démarrage, non compté`, tech });
    }
    // twin, safety, config alerts; rejects grouped (15 s)
    const alerts = (state.alerts || []).slice().sort((a, b) => (a.ts || 0) - (b.ts || 0));
    let grp = null;
    const twinGroups = {};
    for (const a of alerts) {
      if (a.type === "twin_divergence" || a.type === "twin_drift") {
        const key = `${a.type}:${a.twin || a.machine}:${a.state}`;
        const g = twinGroups[key];
        if (g && a.ts - g.last <= 5000) {
          g.items.push(a);
          g.last = a.ts;
          continue;
        }
        twinGroups[key] = { items: [a], last: a.ts, first: a.ts };
        ev.push({ ts: a.ts, kind: "twin", group: twinGroups[key] });
      } else if (a.type === "security_reject") {
        if (grp && a.ts - grp.last <= 15000) {
          grp.items.push(a);
          grp.last = a.ts;
          continue;
        }
        grp = { items: [a], last: a.ts };
        ev.push({ ts: a.ts, kind: "reject", group: grp });
      } else if (a.type === "cutoff_tripped" || a.type === "leak_detected") {
        ev.push({ ts: a.ts, kind: "safety", tone: a.state === "cleared" ? "ok" : "warning", text: alertText(a, contract), tech: a.machine });
      } else if (a.type === "descaling") {
        ev.push({ ts: a.ts, kind: "health", tone: a.state === "cleared" ? "ok" : "caution",
          text: a.state === "cleared" ? `Échangeur du groupe froid de nouveau propre` : `Encrassement de l'échangeur du groupe froid : à détartrer (efficacité ${pct(100 - a.drop_pct, 0)})`,
          tech: [`${a.machine}.${a.variable}`, a.cleanliness_factor !== undefined ? `facteur de propreté ${num(a.cleanliness_factor, 3)}` : "", a.source || ""].filter(Boolean).join(" · ") });
      } else if (a.type === "config_rejected") {
        ev.push({ ts: a.ts, kind: "config", tone: "warning", text: `Configuration refusée par la passerelle${a.file ? " : " + a.file.split(/[\\/]/).pop() : ""}`, tech: (a.reasons || []).join(" · ") });
      }
    }
    for (const e of ev) {
      if (e.kind === "twin") {
        const items = e.group.items;
        const a = items[0];
        const vars = [...new Set(items.map((x) => varLabel(x.variable)))];
        const what = machineLabel(contract, a.machine || a.twin) + (vars.length ? " (" + vars.slice(0, 3).join(", ") + (vars.length > 3 ? ", …" : "") + ")" : "");
        const worst = items.reduce((m, x) => (Math.abs(x.diff || 0) > Math.abs(m.diff || 0) ? x : m), a);
        const q = fmt(Math.abs(worst.diff), worst.unit, worst.unit === "ratio" ? 0 : 1);
        if (a.type === "twin_drift") {
          e.tone = a.state === "cleared" ? "ok" : "caution";
          e.text = a.state === "cleared" ? `Dérive du jumeau terminée : ${what}` : `Dérive lente du jumeau : ${what}, écart ${q}`;
        } else {
          e.tone = a.state === "cleared" ? "ok" : "caution";
          e.text = a.state === "cleared" ? `Jumeau aligné de nouveau : ${what}` : `Jumeau ≠ réel : ${what}, écart ${q}`;
        }
        e.tech = items.map((x) => `${x.twin || ""}→${x.machine}.${x.variable}`).join(" · ");
        delete e.group;
      } else if (e.kind === "reject") {
        const items = e.group.items;
        const c = {};
        for (const x of items) c[x.reason] = (c[x.reason] || 0) + 1;
        const why = Object.entries(c).map(([r, k]) => (REJECT_SHORT[r] || r) + (k > 1 ? NB + "×" + k : "")).join(", ");
        const sites = [...new Set(items.map((x) => x.site).filter(Boolean))];
        e.tone = "warning";
        e.text = `${items.length === 1 ? "1 paquet rejeté" : items.length + " paquets rejetés"}${sites.length ? " (" + sites.join(", ") + ")" : ""} : ${why}`;
        e.tech = [...new Set(items.map((x) => x.kid))].join(", ");
        delete e.group;
      }
    }
    // the tamper demo (a COPY of the database, checked offline)
    const td = state.tamper_demo;
    if (td && isNum(td.ts)) {
      ev.push({
        ts: td.ts, kind: "tamper", tone: td.tampered === "TAMPERED" ? "proof" : "warning",
        text: td.tampered === "TAMPERED" ? `Copie falsifiée de la base détectée : ${VERDICT_FR.TAMPERED}` : `Démo falsification : ${VERDICT_FR[td.tampered] || td.tampered || "?"}`,
        tech: td.changed || "",
      });
    }
    // board transitions observed by the page
    for (const t of siteEvents || []) {
      const txt = { offline: `${t.site} hors ligne : plus aucun paquet`, local: `${t.site} en mode local (contrôleur perdu)`, online: `${t.site} de retour en ligne` }[t.to];
      if (txt) ev.push({ ts: t.ts, kind: "site", tone: t.to === "online" ? "ok" : t.to === "local" ? "caution" : "warning", text: txt, tech: t.site });
    }
    ev.sort((a, b) => b.ts - a.ts);
    return ev.slice(0, n || 6);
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

  /** Values of `other` (a ring) at the times `ts` (s): nearest sample within `tol` s, else null. */
  function nearest(other, ts, fn, tol) {
    const out = [];
    let j = 0;
    for (const t of ts) {
      while (j + 1 < other.t.length && Math.abs(other.t[j + 1] - t) <= Math.abs(other.t[j] - t)) j++;
      out.push(other.t.length && Math.abs(other.t[j] - t) <= tol ? fn(other.rows[j]) : null);
    }
    return out;
  }

  function hashscanTopic(contract) {
    const h = contract.hedera || {};
    return h.topic ? `https://hashscan.io/${h.network || "testnet"}/topic/${h.topic}` : null;
  }

  const api = {
    WAIT, NB, UNIT, VAR_FR, MODE_FR, STATE_FR, SETTLE_FR, VERDICT_FR, REJECT_FR, ACT_FR, isNum, fmt, num, pct,
    energy, power, time, period, ago, varLabel, machineLabel, quantityLabel, mean, soc, pipeHeat, heatColor,
    coldColor, lossPct, settleTone, alertText, alertTech, alertTone, alertSource, siteOnline, siteLastSeen,
    siteStatus, value, timeline, pushPoint, column, nearest, hashscanTopic,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.ArgoStore = api;
})(typeof window !== "undefined" ? window : globalThis);
