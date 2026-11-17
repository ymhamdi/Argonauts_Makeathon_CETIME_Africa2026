/* ARGONAUTS dashboard: WebSocket client + the 8 screens. Read-only: the page never sends
   anything to the plant. Every string from the feed goes through esc() before display. */
(function () {
  "use strict";
  const S = window.ArgoStore;
  const $ = (id) => document.getElementById(id);
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (s) => String(s === null || s === undefined ? "" : s).replace(/[&<>"']/g, (c) => ESC[c]);
  const WAIT = `<span class="wait">${S.WAIT}</span>`;
  const KEEP_S = 900; // history kept in the page
  const WINDOW_S = 600; // seconds shown on the live charts

  let contract = null;
  let state = null;
  let aas = null;
  let wsUp = false;
  const rings = {}; // series key -> {t: [s], rows: [values]}
  const SCREENS = ["vue", "preuve", "tuyau", "alertes", "ia", "jumeau", "machines", "site"];
  let screen = SCREENS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "vue";
  let siteSel = new URLSearchParams(location.search).get("site") || "site1";
  let aasSel = "heater_1";
  const seenRows = new Set();

  // ------------------------------------------------------------------ WebSocket
  function connect() {
    const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
    ws.onopen = () => {
      wsUp = true;
    };
    ws.onmessage = (ev) => {
      let m;
      try {
        m = JSON.parse(ev.data);
      } catch (e) {
        return;
      }
      if (m.t === "hello") {
        contract = m.contract;
        state = m.state;
        aas = m.aas;
        for (const k of Object.keys(rings)) delete rings[k];
        for (const [k, pts] of Object.entries(m.series || {})) {
          const r = (rings[k] = { t: [], rows: [] });
          for (const [t, v] of pts) S.pushPoint(r, t, v, KEEP_S);
        }
        $("cv").textContent = contract.version;
        render();
      } else if (m.t === "state") {
        state = m.state;
        render();
      } else if (m.t === "pts") {
        for (const [k, t, v] of m.points) S.pushPoint(rings[k] || (rings[k] = { t: [], rows: [] }), t, v, KEEP_S);
        chartsDirty = true;
      }
    };
    ws.onclose = () => {
      wsUp = false;
      renderFeed();
      setTimeout(connect, 2000);
    };
  }

  // ------------------------------------------------------------------ navigation
  function show(name) {
    screen = SCREENS.includes(name) ? name : "vue";
    for (const sec of document.querySelectorAll(".screen")) sec.hidden = sec.dataset.screen !== screen;
    for (const a of document.querySelectorAll("#nav a")) a.classList.toggle("on", a.getAttribute("href") === "#" + screen);
    render();
    for (const c of Object.values(charts)) if (c.u) c.u.setSize(size(c.el));
  }
  window.addEventListener("hashchange", () => show(location.hash.slice(1)));

  // ------------------------------------------------------------------ helpers
  const M = (m) => (state && state.machines[m]) || {};
  const L = (m) => (M(m).latest && M(m).latest.values) || null;
  const info = (m) => contract.machines[m] || {};
  const unitOf = (m, v) => ((info(m).variables || {})[v] || {}).unit;
  const kindOf = (m, v) => ((info(m).variables || {})[v] || {}).kind;
  function val(m, v, digits) {
    const x = S.value(state, contract, m, v);
    const s = S.fmt(x.v, unitOf(m, v), digits);
    return s === null ? null : s;
  }
  function kpi(label, value, note, cls) {
    return `<div class="kpi"><span class="k">${esc(label)}</span><span class="v ${cls || ""}">${value === null ? WAIT : esc(value)}</span>${note ? `<span class="n">${note}</span>` : ""}</div>`;
  }
  function badge(text, tone, fill) {
    return `<span class="badge ${fill ? "fill " : ""}tone-${tone}">${esc(text)}</span>`;
  }
  function modeBadge(site) {
    const md = state.sites[site] && state.sites[site].mode.mode;
    if (!md) return `<span class="tag">mode : ${S.WAIT}</span>`;
    const x = S.MODE_FR[md] || { text: md, tone: "muted" };
    const o = S.siteOnline(state, contract, site);
    if (o.known && o.on === 0) {
      const last = lastSeen(site);
      return badge(`STM32 injoignable (dernier mode : ${x.text})`, "warning") + (last ? ` <span class="muted">dernière donnée ${S.ago(last, state.now)}</span>` : "");
    }
    return badge("STM32 : " + x.text, x.tone, x.tone !== "ok");
  }
  function onlineLine(site) {
    const o = S.siteOnline(state, contract, site);
    if (!o.known) return `<span class="tag">${S.WAIT}</span>`;
    const all = o.on === o.total;
    return `<span><i class="dot ${o.on === 0 ? "off" : all ? "on" : ""}"></i>${o.on === 0 ? "HORS LIGNE" : "en ligne"} ${o.on}/${o.total} machines</span>`;
  }
  function lastSeen(site) {
    let best = null;
    for (const [m, i] of Object.entries(contract.machines)) {
      if (i.site !== site) continue;
      const lt = M(m).latest;
      if (lt && (best === null || lt.rx > best)) best = lt.rx;
    }
    return best;
  }
  function tempColor(t) {
    if (!S.isNum(t)) return "var(--panel-2)";
    const x = Math.max(0, Math.min(1, (t - 15) / 45));
    return `hsl(${210 - 195 * x}, 62%, ${62 - 8 * x}%)`;
  }
  function socBar(m, cls) {
    const v = S.soc(info(m), L(m), contract);
    if (v === null) return `<div class="socbar"><b class="wait">SOC : ${S.WAIT}</b></div>`;
    return `<div class="socbar ${cls}"><i style="width:${(v * 100).toFixed(1)}%"></i><b>SOC ${S.num(v * 100, 0)} %</b></div>`;
  }
  function tags(m, v) {
    const i = info(m);
    const out = [];
    const k = kindOf(m, v);
    if (i.shared && i.shared[v]) out.push(`<span class="tag">de ${esc(i.shared[v].split(".")[0])}</span>`);
    else if (k === "estimated") out.push(`<span class="tag">estimé</span>`);
    if (v === "Q_cold") out.push(`<span class="tag">émulé (loi COP)</span>`);
    if (contract.machines[m] && contract.machines[m].site === "site3") out.push(`<span class="tag sim">simulé</span>`);
    const lt = M(m).latest;
    if (lt && (lt.below_range || []).includes(v)) out.push(`<span class="tag tone-caution">sous la plage du débitmètre</span>`);
    return out.join(" ");
  }
  function hashscan(h, verifyRow) {
    if (verifyRow && verifyRow.hashscan) return `<a href="${esc(verifyRow.hashscan)}" target="_blank" rel="noopener">HashScan #${esc(h ? h.seq : verifyRow.hedera_seq)}</a>`;
    if (h && h.seq !== undefined && h.seq !== null) {
      const topic = S.hashscanTopic(contract);
      return topic ? `<a href="${esc(topic)}" target="_blank" rel="noopener">HashScan #${esc(h.seq)}</a>` : `#${esc(h.seq)}`;
    }
    return `<span class="muted">—</span>`;
  }
  function realSettlements() {
    return (state.settlements || []).filter((s) => s.type !== "settlement_sim" && s.pipe === "pipe_12" && s.status);
  }

  // ------------------------------------------------------------------ header
  function renderFeed() {
    const el = $("feed");
    if (!wsUp) {
      el.textContent = "serveur du tableau de bord injoignable : reconnexion…";
      el.className = "feed down";
      return;
    }
    if (!state) return;
    const f = state.feed;
    const age = S.ago(f.last_msg, state.now);
    if (f.mode === "nats") {
      el.textContent = `NATS en direct · dernier message ${age}`;
      el.className = "feed";
    } else if (f.mode === "sqlite") {
      el.textContent = `NATS silencieux${f.nats ? "" : " (déconnecté)"} : dernières valeurs de la base locale${age ? " · dernier message " + age : ""}`;
      el.className = "feed down";
    } else {
      el.textContent = f.nats ? "NATS connecté : " + S.WAIT : `NATS non connecté${f.nats_error ? " (" + f.nats_error + ")" : ""} : ${S.WAIT}`;
      el.className = "feed down";
    }
  }
  function renderTicker() {
    const t = $("ticker");
    const STATEFUL = ["twin_divergence", "twin_drift", "cutoff_tripped"];
    const act = (state.active || []).slice().sort((x, y) => (y.ts || 0) - (x.ts || 0));
    const oneShot = (state.alerts || []).find((x) => !STATEFUL.includes(x.type) && x.severity !== "info" && state.now - (x.ts || 0) < 90000);
    const a = [oneShot, act[0]].filter(Boolean).sort((x, y) => (y.ts || 0) - (x.ts || 0))[0];
    const fresh = !!a;
    t.hidden = !fresh;
    if (fresh) {
      t.className = "ticker tone-" + S.alertTone(a);
      t.innerHTML = `<time>${S.time(a.ts)}</time><span>${esc(S.alertText(a, contract))}</span>`;
    }
    const n = (state.active || []).length;
    $("nav-alerts").hidden = n === 0;
    $("nav-alerts").textContent = n;
  }

  // ------------------------------------------------------------------ a. overview
  function body(id, legend) {
    const el = $(id);
    if (!el.querySelector(".tile-body")) {
      el.innerHTML = `<div class="tile-body"></div><div class="legend-line">${legend}</div><div class="plot-area ov-plot" id="${id}-plot"></div>`;
    }
    return el.querySelector(".tile-body");
  }
  function renderOverview() {
    // site1
    const s1 = $("tile-site1");
    const t = L("tank_hot_1");
    const off1 = S.siteOnline(state, contract, "site1");
    s1.className = "ov-site" + (off1.known && off1.on === 0 ? " off" : "") + " mode-" + ((state.sites.site1 || {}).mode || {}).mode;
    const layers = ["T_top", "T_upper", "T_lower", "T_bot"]
      .map((v) => {
        const x = t ? t[v] : null;
        return `<div style="background:${tempColor(x)}">${S.isNum(x) ? S.num(x, 1) : "—"}<span>${S.varLabel(v)}</span></div>`;
      })
      .join("");
    const cut = L("heater_1") ? L("heater_1").cutoff_tripped : undefined;
    body("tile-site1", `<span><i style="background:${css("--ink")}"></i>T_top</span><span><i style="background:#4f9ad6"></i>T_bot</span><span><i style="background:${css("--warning")}"></i>limite MPC 55 °C</span><span>10 dernières minutes</span>`).innerHTML = `
      <div class="tile-head"><h2>site1</h2><span class="name">source de chaleur</span>${badge("RÉEL", "muted")}</div>
      <div class="tile-row">${onlineLine("site1")} ${modeBadge("site1")}</div>
      <div class="strat"><div class="layers" title="ballon chaud, 4 couches (°C)">${layers}</div>
        <div class="kpis" style="flex:1">
          ${kpi("Chauffage", val("heater_1", "P_heater"), "consigne " + (val("heater_1", "duty") || "—"))}
          ${kpi("Thermostat KSD301", cut === undefined ? null : cut ? "OUVERT" : "fermé", "coupe seul à 60 °C", cut ? "tone-warning" : "small")}
          ${kpi("Pompe 1 débit", val("pump_1", "flow_rate", 2), "de meter_out_1 · consigne " + (val("pump_1", "duty") || "—"))}
          ${kpi("Ambiante", val("ambient_1", "T_amb"), null, "small")}
        </div></div>
      ${socBar("tank_hot_1", "hot")}<span class="soc-cap">SOC indicatif : moyenne des 4 couches entre ${esc(info("tank_hot_1").params.T_in_min)} °C (0 %) et ${esc(contract.control.T_max_mpc)} °C (100 %)</span>`;

    // site2
    const s2 = $("tile-site2");
    const off2 = S.siteOnline(state, contract, "site2");
    s2.className = "ov-site" + (off2.known && off2.on === 0 ? " off" : "") + " mode-" + ((state.sites.site2 || {}).mode || {}).mode;
    body("tile-site2", `<span><i style="background:#4f9ad6"></i>T_cold (°C)</span><span><i style="background:${css("--ink")}"></i>T_drive (°C)</span><span>10 dernières minutes</span>`).innerHTML = `
      <div class="tile-head"><h2>site2</h2><span class="name">production de froid</span>${badge("RÉEL", "muted")}</div>
      <div class="tile-row">${onlineLine("site2")} ${modeBadge("site2")}</div>
      <div class="kpis">
        ${kpi("Eau froide", val("tank_cold_1", "T_cold"))}
        ${kpi("Entrée chiller (T_drive)", val("chiller_1", "T_drive"), "sonde d'entrée du tuyau (meter_in_2)")}
        ${kpi("Q_cold", val("chiller_1", "Q_cold"), "chiller à absorption émulé (loi COP), estimé")}
        ${kpi("Module Peltier", val("chiller_1", "P_peltier"), "électrique, estimé · consigne " + (val("chiller_1", "duty") || "—"))}
        ${kpi("Pompe 2", val("pump_2", "duty"), "débit : n/a (pas de débitmètre)", "small")}
        ${kpi("Ambiante", val("ambient_2", "T_amb"), null, "small")}
      </div>
      ${socBar("tank_cold_1", "cold")}<span class="soc-cap">SOC indicatif : T_cold entre ${esc(info("tank_cold_1").params.T_in_max)} °C (0 %) et ${esc(info("tank_cold_1").params.T_min)} °C (100 %)</span>`;

    // pipe_12
    const mo = L("meter_out_1"), mi = L("meter_in_2");
    const q1 = S.pipeHeat(info("meter_out_1"), mo), q2 = S.pipeHeat(info("meter_in_2"), mi);
    const below = (M("meter_out_1").latest || {}).below_range || [];
    const flowing = mo && S.isNum(mo.flow) && mo.flow > 0;
    const last = realSettlements()[0];
    const st = last ? S.SETTLE_FR[last.status] || { text: last.status, tone: "muted" } : null;
    $("pipe-12").innerHTML = `
      <div class="pipe-title">pipe_12 · site1 → site2</div><div class="muted">eau chaude, tuyau réel</div>
      <div class="pipe-line ${flowing ? "flow" : ""} ${below.length ? "below" : ""}"></div>
      <div class="pipe-big">${mo && S.isNum(mo.flow) ? esc(S.fmt(mo.flow, "L/min", 2)) : WAIT}</div>
      <div class="muted">${below.length ? '<span class="tone-caution">sous la plage du débitmètre (1,0 L/min)</span>' : "débit signé par meter_out_1"}</div>
      <div class="pipe-box"><span>aller ${val("meter_out_1", "T_supply") || "—"} · retour ${val("meter_out_1", "T_return") || "—"}</span>
        <span>chaleur envoyée <b>${q1 === null ? "—" : esc(S.fmt(q1, "W"))}</b> · reçue <b>${q2 === null ? "—" : esc(S.fmt(q2, "W"))}</b></span>
        <span class="muted" style="font-size:13px">ṁ·c_p·(T_aller − T_retour) des valeurs signées</span></div>
      <div class="pipe-box ${last && last.status === "mismatch" ? "st-warning" : ""}">
        ${last ? `<span>Règlement ${S.period(last.period_start)} : ${badge(st.text, st.tone, st.tone !== "muted")}</span>
        <span>envoyé ${esc(S.fmt(last.e_sent_kwh, "kWh"))} · reçu ${esc(S.fmt(last.e_received_kwh, "kWh"))}</span>
        <span>perte ${esc(S.num(last.loss_pct, 1))} % (tolérance ${esc(S.num(last.tolerance_pct, 0))} %)</span>` : `<span>Règlement : ${WAIT}</span>`}
      </div>`;

    // site3, the twin
    const tw = L("twin_tank_hot_1");
    const sims = (state.settlements || []).filter((s) => s.type === "settlement_sim" && s.status);
    const ls = sims[0];
    const gaps = Object.entries(state.gaps || {}).flatMap(([tw2, vs]) => Object.entries(vs).map(([v, g]) => ({ tw: tw2, v, g })));
    const worst = gaps.sort((a, b) => Math.abs(b.g.diff) / b.g.threshold - Math.abs(a.g.diff) / a.g.threshold)[0];
    const activeDiv = (state.active || []).filter((a) => a.type === "twin_divergence" || a.type === "twin_drift");
    body("tile-site3", `<span><i style="background:${css("--ink")}"></i>T_top mesuré (site1)</span><span><i style="background:${css("--sim")}"></i>T_top jumeau (prédiction)</span><span>°C, 10 dernières minutes</span>`).innerHTML = `
      <div class="tile-head"><h2>site3</h2><span class="name">jumeau numérique de site1 + site2</span>${badge("SIMULÉ", "sim", true)}
        ${onlineLine("site3")} ${activeDiv.length ? badge(activeDiv.length + " divergence(s)", "caution", true) : ""}</div>
      <div class="kpis">
        ${kpi("Ballon chaud (haut)", tw ? S.fmt(tw.T_top, "degC") : null, "prédiction")}
        ${kpi("Ballon chaud (bas)", tw ? S.fmt(tw.T_bot, "degC") : null, "prédiction")}
        ${kpi("Eau froide", val("twin_tank_cold_1", "T_cold"), "prédiction")}
        ${kpi("Q_cold", val("twin_chiller_1", "Q_cold"), "émulé (loi COP), prédiction")}
        ${kpi("Plus grand écart", worst ? S.num(Math.abs(worst.g.diff), 2) + " " + (S.UNIT[worst.g.unit] || "") : null, worst ? `${esc(worst.g.real)}.${esc(worst.v)}, seuil ${S.num(worst.g.threshold, 1)}` : "")}
        ${kpi("pipe_13 (virtuel)", ls ? (S.SETTLE_FR[ls.status] || { text: ls.status }).text.split(" (")[0] : null, "settlement_sim : jamais dans les totaux réels", "small")}
      </div>`;

    // side: proofs + alerts
    const bySite = {};
    for (const b of state.batches || []) if (!bySite[b.site] && b.state) bySite[b.site] = b;
    const vm = state.verify_meta || {};
    const proofs = ["site1", "site2"]
      .map((s) => {
        const b = bySite[s];
        if (!b) return `<li><b>${s}</b> ${WAIT}</li>`;
        const x = S.STATE_FR[b.state] || { text: b.state, tone: "muted" };
        const vr = (state.verify || {})[b.batch];
        return `<li class="pl"><b>${s}</b><span>${S.period(b.period_start)} · ${esc(b.n)} enreg.</span>${badge(x.text, x.tone)}<span>${hashscan(b.hedera, vr)}</span></li>`;
      })
      .join("");
    const al = (state.alerts || []).slice(0, 4).map((a) => `<li class="tone-${S.alertTone(a)}"><time>${S.time(a.ts)}</time><span>${esc(S.alertText(a, contract))}</span></li>`).join("");
    $("ov-side").innerHTML = `
      <h2 class="label">Preuve (dernière période ancrée)</h2>
      <div class="verdict"><span class="big ${vm.verdict === "TAMPERED" ? "tone-warning" : vm.verdict === "UNTOUCHED" ? "tone-ok" : "muted"}">${esc(vm.verdict || "…")}</span>
        <span class="muted">vérificateur (Hedera) ${vm.ran_at ? S.ago(vm.ran_at, state.now) : ""}</span></div>
      <ul class="list proofs">${proofs}</ul>
      <h2 class="label gap-top">Dernières alertes</h2>
      <ul class="list">${al || `<li><span></span><span class="muted">aucune alerte</span></li>`}</ul>`;
  }

  // ------------------------------------------------------------------ b. proof
  function renderProof() {
    const vm = state.verify_meta || {};
    const td = state.tamper_demo;
    const tampered = new Set(((td && td.failing) || []).map((f) => f.id));
    $("proof-verdict").innerHTML = `<span class="big ${vm.verdict === "TAMPERED" ? "tone-warning" : vm.verdict === "UNTOUCHED" ? "tone-ok" : "muted"}">${esc(vm.verdict || "vérification…")}</span>
      <span class="muted">base réelle recalculée et comparée aux racines publiées sur Hedera${vm.ran_at ? " · " + S.ago(vm.ran_at, state.now) : ""}${vm.error ? " · " + esc(vm.error) : ""}</span>`;
    const rows = (state.batches || []).filter((b) => b.site !== "site3" && (b.state || Object.keys(b.records).length));
    let html = `<tr><th>Période</th><th>Site</th><th>Enreg.</th><th>Racine de Merkle</th><th>État</th><th>Hedera</th><th>Vérification</th></tr>`;
    for (const b of rows) {
      const x = S.STATE_FR[b.state] || { text: b.state || "en cours", tone: "muted" };
      const vr = (state.verify || {})[b.batch];
      let ver;
      if (!vr) ver = b.state === "anchored" ? `<span class="muted">vérification…</span>` : `<span class="muted">pas encore ancré</span>`;
      else if (vr.pending) ver = `<span class="muted">pas encore ancré</span>`;
      else if (vr.ok) ver = badge("UNTOUCHED", "ok");
      else ver = badge("TAMPERED", "warning", true) + `<div class="muted" style="font-size:13px">${esc((vr.reasons || [])[0] || "")}</div>`;
      const n = b.n !== null && b.n !== undefined ? b.n : Object.keys(b.records).length;
      const isNew = !seenRows.has(b.batch + b.state);
      seenRows.add(b.batch + b.state);
      html += `<tr class="${tampered.has(b.batch) ? "hl" : ""} ${isNew && seenRows.size > rows.length ? "new" : ""}">
        <td>${S.period(b.period_start)}${b.warming_up ? ' <span class="tag">préchauffage</span>' : ""}</td><td>${esc(b.site)}</td><td>${esc(n)}</td>
        <td class="mono" title="${esc(b.root || "")}">${b.root ? esc(b.root.slice(0, 16)) + "…" : "—"}</td>
        <td>${badge(x.text, x.tone)}</td><td>${hashscan(b.hedera, vr)}</td><td>${ver}${tampered.has(b.batch) ? ' <span class="tone-warning" style="font-size:14px">← modifiée dans la COPIE : TAMPERED</span>' : ""}</td></tr>`;
    }
    $("proof-table").innerHTML = rows.length ? html : `<tr><td>${WAIT}</td></tr>`;

    // tamper demo
    if (td) {
      const ok = td.original === "UNTOUCHED" && td.tampered === "TAMPERED";
      $("tamper-card").innerHTML = `<h2 class="label">Démo falsification (une COPIE de la base modifiée) · ${S.time(td.ts)}</h2>
        <div class="tamper"><div>Base réelle : ${badge(td.original || "?", td.original === "UNTOUCHED" ? "ok" : "warning", true)}</div>
        <div style="margin-top:8px">Copie modifiée : <span class="big ${td.tampered === "TAMPERED" ? "tone-warning" : ""}">${esc(td.tampered || "?")}</span></div></div>
        <div class="muted" style="margin-top:6px">${esc(td.changed || "")}</div>
        <ul class="list" style="margin-top:8px">${(td.failing || []).slice(0, 3).map((f) => `<li><span class="tone-warning">${esc(f.kind || "")}</span><span>${esc(f.id)} : ${esc((f.reasons || [])[0] || "")}</span></li>`).join("")}</ul>
        <div class="muted">${ok ? "Détecté : la racine recalculée ne correspond plus à celle publiée sur Hedera." : ""}</div>`;
    } else {
      $("tamper-card").innerHTML = `<h2 class="label">Démo falsification</h2><span class="muted">pas encore lancée (python scripts\\demo.py tamper) : la base réelle est vérifiée en continu ci-contre.</span>`;
    }
    // rejects
    const counts = state.reject_counts || {};
    $("reject-counts").innerHTML = Object.keys(counts).length
      ? Object.entries(counts).map(([r, n]) => `<span class="chip">${esc(S.REJECT_FR[r] || r)}<b>${esc(n)}</b></span>`).join("")
      : `<span class="muted">aucun paquet rejeté depuis le démarrage du tableau de bord</span>`;
    $("reject-list").innerHTML = (state.rejects || [])
      .slice(0, 40)
      .map((r) => `<li><time>${S.time(r.ts)}</time><span><b>${esc(r.kid || "?")}</b> · <span class="tone-warning">${esc(S.REJECT_FR[r.reason] || r.reason)}</span> <span class="muted">${esc((r.subject || "").replace("argonauts.", ""))}</span></span></li>`)
      .join("");
  }

  // ------------------------------------------------------------------ c. pipe & settlement
  function settleRow(s) {
    const x = S.SETTLE_FR[s.status] || { text: s.status, tone: "muted" };
    const p = S.STATE_FR[s.state] || { text: s.state || "", tone: "muted" };
    return `<tr class="${s.status === "mismatch" ? "hl" : ""}"><td>${S.period(s.period_start)}</td><td>${esc(S.num(s.e_sent_kwh, 4) || "—")}</td>
      <td>${esc(S.num(s.e_received_kwh, 4) || "—")}</td><td class="${s.status === "mismatch" ? "tone-warning" : ""}">${esc(S.num(s.loss_pct, 1) || "—")}</td>
      <td>${badge(x.text.split(" (")[0], x.tone, x.tone === "warning")}</td><td>${s.hedera ? hashscan(s.hedera, (state.verify || {})[s.id]) : badge(p.text.split(" :")[0], p.tone)}</td></tr>`;
  }
  function renderSettle() {
    const real = realSettlements();
    const sims = (state.settlements || []).filter((s) => s.type === "settlement_sim" && s.status);
    const head = `<tr><th>Période</th><th>Envoyé kWh</th><th>Reçu kWh</th><th>Perte %</th><th>Statut</th><th>Preuve</th></tr>`;
    $("settle-table").innerHTML = real.length ? head + real.map(settleRow).join("") : `<tr><td>${WAIT}</td></tr>`;
    $("settle-sim-table").innerHTML = sims.length ? head + sims.slice(0, 8).map(settleRow).join("") : `<tr><td>${WAIT}</td></tr>`;
    const s = real[0];
    if (!s) {
      $("settle-head").innerHTML = `<h2 class="label">Dernier règlement pipe_12</h2>${WAIT}`;
      return;
    }
    const x = S.SETTLE_FR[s.status] || { text: s.status, tone: "muted" };
    const lo = -(s.margin_pct || 0), hi = s.tolerance_pct;
    const pos = (v) => Math.max(0, Math.min(100, ((v - (lo - 10)) / (hi + 20 - lo)) * 100));
    $("settle-head").innerHTML = `<h2 class="label">Dernier règlement pipe_12 · période ${S.period(s.period_start)}–${S.period(s.period_end)}</h2>
      <div class="kpis">
        ${kpi("Statut", x.text.split(" (")[0].toUpperCase(), x.text.includes("(") ? esc(x.text.split("(")[1].replace(")", "")) : "", "small tone-" + x.tone)}
        ${kpi("Envoyé (meter_out_1, site1)", S.fmt(s.e_sent_kwh, "kWh"), `${esc(s.sent.n)} lectures signées`)}
        ${kpi("Reçu (meter_in_2, site2)", S.fmt(s.e_received_kwh, "kWh"), `${esc(s.received.n)} lectures signées`)}
        ${kpi("Perte", S.num(s.loss_pct, 1) + " %", `admise : ${S.num(lo, 0)} à ${S.num(hi, 0)} % (attendue ${S.num(s.expected_loss_pct, 0)} %)`, s.status === "mismatch" ? "tone-warning" : "")}
      </div>
      <div class="socbar" style="margin-top:10px" title="bande de tolérance">
        <i style="left:${pos(lo)}%;width:${pos(hi) - pos(lo)}%;background:var(--grid)"></i>
        <i style="left:calc(${pos(s.loss_pct)}% - 3px);width:6px;background:${s.status === "mismatch" ? "var(--warning)" : "var(--ink)"}"></i>
        <b>perte ${esc(S.num(s.loss_pct, 1))} %</b></div>
      ${s.reason ? `<div class="${s.status === "mismatch" ? "tone-warning" : "muted"}" style="margin-top:6px">raison (passerelle) : ${esc(s.reason)}</div>` : ""}`;
  }

  // ------------------------------------------------------------------ d. alerts
  function alertLi(a, compact) {
    return `<li class="tone-${S.alertTone(a)}">${compact ? "" : `<time>${S.time(a.ts)}</time>`}<span class="src">${esc(S.alertSource(a))}${a.state === "cleared" ? " · levée" : ""}</span><span>${esc(S.alertText(a, contract))}</span></li>`;
  }
  function renderAlerts() {
    const all = state.alerts || [];
    $("alert-list").innerHTML = all.length ? all.slice(0, 80).map((a) => alertLi(a)).join("") : `<li class="tone-muted"><span></span><span></span><span>aucune alerte</span></li>`;
    const act = state.active || [];
    $("alert-active").innerHTML = act.length ? act.map((a) => alertLi(a, true)).join("") : `<li class="tone-muted"><span></span><span>aucune alerte active</span></li>`;
    const ev = state.demo_events || [];
    const EV = { start: "démarrage de la pile", sim: "nœuds simulés lancés", tamper: "démo falsification", overclaim: "démo surdéclaration (site1)", netcut: "démo coupure réseau", divergence: "démo divergence du jumeau", badconfig: "démo configuration invalide", step: "étape" };
    $("demo-events").innerHTML = ev.length
      ? ev.map((e) => `<li><time>${S.time(e.ts)}</time><span>${esc(EV[e.kind] || e.kind)}${e.phase ? " : " + esc(e.phase) : ""}${e.detail ? ` <span class="muted">${esc(e.detail)}</span>` : ""}</span></li>`).join("")
      : `<li><span></span><span class="muted">aucune étape de démo lancée</span></li>`;
  }

  // ------------------------------------------------------------------ e. AI
  const ACT = ["heater_1", "pump_1", "chiller_1", "pump_2"];
  const ACT_FR = { heater_1: "chauffage", pump_1: "pompe 1", chiller_1: "Peltier", pump_2: "pompe 2" };
  function renderAI() {
    const pl = state.planner || {};
    const kind = { edge_ai: "MPC edge_ai (MILP, HiGHS)", "stand-in": "plan fixe de démonstration" }[pl.kind] || (pl.kind ? pl.kind : "planificateur externe ou inconnu");
    const plan = (state.plans || [])[0];
    const log = (pl.log || []).slice(-1)[0];
    let rows = "";
    for (const m of ACT) {
      const rq = (state.requests || {})[m];
      const sp = (state.setpoints || {})[m];
      const meas = L(m) ? L(m).duty : null;
      const st = plan && plan.machines[m] ? plan.machines[m].state : null;
      rows += `<div class="duty-row"><span>${ACT_FR[m]}</span>
        <div class="duty-bar" title="barre : demandé · trait : mesuré">${rq ? `<i style="width:${rq.value * 100}%"></i>` : ""}${S.isNum(meas) ? `<u style="left:calc(${meas * 100}% - 1px)"></u>` : ""}</div>
        <span>${rq ? esc(S.fmt(rq.value, "ratio")) : "—"}</span><span class="${st === "refusée" ? "tone-warning" : st === "acceptée" ? "tone-ok" : "muted"}" style="font-size:14px">${esc(st || "")}</span></div>
        <div class="muted" style="font-size:13px;margin:-4px 0 6px 7em">appliqué ${sp ? esc(S.fmt(sp.value, "ratio")) : "—"} · mesuré ${S.isNum(meas) ? esc(S.fmt(meas, "ratio")) : "—"}</div>`;
    }
    const ps = state.plan_stats || {};
    const kr = (pl.keeper_rejects || []).length;
    const until = Math.max(0, ...ACT.map((m) => ((state.setpoints || {})[m] || {}).valid_until || 0));
    const modes = ["site1", "site2"].map((s) => `<div class="tile-row" style="margin:4px 0"><b>${s}</b> ${modeBadge(s)}</div>`).join("");
    $("ia-decision").innerHTML = `<h2 class="label">Décision actuelle du planificateur</h2>
      <div class="tile-row"><b>${esc(kind)}</b></div>
      <div class="muted" style="margin:4px 0 10px">${plan ? `plan <span class="mono">${esc(plan.plan_id)}</span> · ${S.time(plan.ts)}${until ? " · valable jusqu'à " + S.time(until) : ""}` : WAIT}</div>
      ${rows}
      <div class="kpis" style="margin-top:14px">
        ${kpi("Consignes acceptées", String(ps.accepted || 0), "par le gardien de consignes (12 derniers plans)", "tone-ok")}
        ${kpi("Refusées", String((ps.rejected || 0) + 0), kr ? kr + " refus dans keeper.log" : "aucun refus dans keeper.log", ps.rejected || kr ? "tone-warning" : "")}
        ${log ? kpi("Temps de résolution", S.num(log.solve_s, 2) + " s", "dernier plan MPC") : ""}
      </div>
      <h2 class="label gap-top">Mode de chaque carte (STM32)</h2>${modes}`;
    // planner log panel
    const lines = (pl.log || []).slice().reverse().slice(0, 6);
    $("ia-log").innerHTML = `<h2 class="label">Journal du MPC (planner.log)</h2>` + (lines.length
      ? `<ul class="list">${lines.map((x) => {
          const rules = Object.entries(x.rules || {}).filter(([, v]) => v).map(([k]) => k);
          const slack = Object.entries(x.slack || {}).filter(([, v]) => v > 0).map(([k, v]) => `${k} ${S.num(v, 2)}`);
          return `<li><time>${S.time(x.ts)}</time><span>${Object.entries(x.duties || {}).map(([m, v]) => `${ACT_FR[m] || esc(m)} ${S.num(v * 100, 0)} %`).join(" · ")}
            <div class="muted" style="font-size:13px">résolu en ${S.num(x.solve_s, 2)} s${rules.length ? " · règles : " + esc(rules.join(", ")) : ""}${slack.length ? " · marges : " + esc(slack.join(", ")) : ""}</div></span></li>`;
        }).join("")}</ul>`
      : `<span class="muted">${pl.kind === "edge_ai" ? S.WAIT : "pas de journal MPC (planificateur : " + esc(kind) + ")"}</span>`);
  }

  // ------------------------------------------------------------------ f. twin vs real
  const TWIN_CARDS = [
    ["twin_tank_hot_1", "T_top"], ["twin_tank_hot_1", "T_upper"], ["twin_tank_hot_1", "T_bot"],
    ["twin_tank_cold_1", "T_cold"], ["twin_heater_1", "P_heater"], ["twin_chiller_1", "Q_cold"],
    ["meter_in_3", "flow"], ["meter_in_3", "T_supply"], ["twin_heater_1", "duty"],
  ];
  function twinCards() {
    return TWIN_CARDS.filter(([t, v]) => contract.machines[t] && (contract.machines[t].variables || {})[v]);
  }
  function renderTwin() {
    const thr = (contract.sites.find((s) => s.id === "site3") || {}).divergence_thresholds || {};
    const cus = (contract.sites.find((s) => s.id === "site3") || {}).drift_cusum;
    const act = (state.active || []).filter((a) => a.type === "twin_divergence" || a.type === "twin_drift");
    $("twin-head").innerHTML = `<div class="tile-row"><b>site3 ${badge("SIMULÉ", "sim", true)} comparé à site1 / site2</b>
      <span class="muted">écart = jumeau − mesuré ; alerte au-delà du seuil : ${Object.entries(thr).map(([u, x]) => `${S.num(x, 1)} ${esc(S.UNIT[u] !== undefined ? S.UNIT[u] || "" : u)}`).join(" · ")}${cus ? " · CUSUM sur |écart| (seuils dans le contrat)" : ""}</span>
      ${act.length ? act.map((a) => badge(`${a.type === "twin_drift" ? "dérive" : "divergence"} ${a.machine}.${a.variable}`, "caution", true)).join(" ") : '<span class="tone-ok">aucune divergence active</span>'}</div>`;
    const grid = $("twin-grid");
    const cards = twinCards();
    if (grid.children.length !== cards.length) {
      grid.innerHTML = cards.map(([t, v]) => `<div class="panel twin-card" id="tc-${t}-${v}"><div class="hd"></div><div class="legend-line"></div><div class="plot-area" id="tp-${t}-${v}"></div>${cus ? `<div class="plot-area cusum-area" id="tq-${t}-${v}"></div>` : ""}</div>`).join("");
    }
    for (const [t, v] of cards) {
      const el = $(`tc-${t}-${v}`);
      const real = contract.machines[t].twin_of;
      const g = ((state.gaps || {})[t] || {})[v];
      const c = ((state.cusum || {})[t] || {})[v];
      const raised = act.some((a) => a.twin === t && a.variable === v);
      el.classList.toggle("raised", raised);
      const u = unitOf(t, v);
      el.querySelector(".hd").innerHTML = `<span><b>${esc(real)}.${esc(v)}</b> <span class="muted">${esc(S.varLabel(v))}</span></span>
        <span class="gap ${g && Math.abs(g.diff) > g.threshold ? "tone-caution" : ""}">${g ? (g.diff >= 0 ? "+" : "") + esc(S.fmt(g.diff, u, u === "ratio" ? 0 : 2)) : "—"}</span>`;
      el.classList.toggle("drift", !!(c && c.over));
      el.querySelector(".legend-line").innerHTML = `<span><i style="background:${css("--ink")}"></i>mesuré</span><span><i style="background:${css("--sim")}"></i>jumeau (prédiction)</span>
        <span>seuil ±${g ? esc(S.fmt(g.threshold, u, 1)) : "—"}</span>${c ? `<span class="${c.over ? "tone-caution" : ""}"><i style="background:${css("--caution")}"></i>CUSUM ${esc(S.num(c.s, 2))} / seuil ${esc(S.num(c.threshold, 1))} (marge ${esc(S.num(c.margin, u === "L/min" || u === "ratio" ? 2 : 1))})</span>` : ""}`;
    }
  }

  // ------------------------------------------------------------------ g. machines (AAS)
  function renderAAS() {
    if (!aas) {
      $("aas-types").innerHTML = `<h2 class="label">Types → instances (AAS)</h2><span class="wait">AAS pas encore construit : python scripts\\demo.py aas (ou python -m aas build)</span>`;
      $("aas-detail").innerHTML = "";
      return;
    }
    if (!$("aas-types").dataset.built) {
      $("aas-types").dataset.built = "1";
      $("aas-types").innerHTML = `<h2 class="label">Types → instances · ${aas.types.length} types, ${aas.types.reduce((n, t) => n + t.instances.length, 0)} instances (Asset Administration Shell, aas/)</h2>
        <ul class="type-list">${aas.types.map((t) => `<li><span class="t">${esc(t.name)}</span> <span class="muted" style="font-size:14px">${esc((t.description || "").split(".")[0])}</span>
          <div class="inst">${t.instances.map((i) => `<button data-m="${esc(i.name)}" class="${i.nameplate.Simulated === "true" || i.nameplate.Simulated === true ? "sim" : ""}">${esc(i.name)}</button>`).join("")}</div></li>`).join("")}</ul>`;
      $("aas-types").addEventListener("click", (e) => {
        const b = e.target.closest("button[data-m]");
        if (b) {
          aasSel = b.dataset.m;
          renderAAS();
        }
      });
    }
    for (const b of $("aas-types").querySelectorAll("button[data-m]")) b.classList.toggle("on", b.dataset.m === aasSel);
    let inst = null, typ = null;
    for (const t of aas.types) for (const i of t.instances) if (i.name === aasSel) (inst = i), (typ = t);
    if (!inst) return;
    const np = inst.nameplate;
    const origin = (p) => {
      const o = [];
      if (p.source) o.push(`source : ${esc(p.source)}`);
      if (p.estimated_by) o.push(`<span class="tone-caution">estimé par ${esc(p.estimated_by)}</span>`);
      if (p.to_measure === "True" || p.to_measure === "true") o.push(`<span class="tone-caution">à mesurer</span>`);
      return o.join(" · ") || "—";
    };
    $("aas-detail").innerHTML = `<h2 class="label">${esc(inst.name)} · instance de ${esc(typ.name)} <span class="mono" style="font-size:13px">${esc(inst.id)}</span></h2>
      <div class="tile-row" style="margin-bottom:8px">site <b>${esc(np.SiteId)}</b> · carte ${esc(np.Device)} ${np.Simulated === "true" ? badge("SIMULÉ", "sim", true) : badge("RÉEL", "muted")} ${np.TwinOf ? `jumeau de <b>${esc(np.TwinOf)}</b>` : ""} ${np.Variant ? "· variante " + esc(np.Variant) : ""}</div>
      <table class="tbl"><tr><th>Paramètre</th><th>Valeur</th><th>Unité</th><th>Origine</th></tr>
      ${inst.parameters.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.value)}</td><td>${esc(p.unit || "")}</td><td>${origin(p)}${p.note ? `<div class="muted" style="font-size:13px">${esc(p.note)}</div>` : ""}</td></tr>`).join("") || `<tr><td class="muted">aucun paramètre</td></tr>`}</table>
      <h2 class="label gap-top">Variables du type ${esc(typ.name)}</h2>
      <table class="tbl"><tr><th>Variable</th><th>Unité</th><th>Nature</th><th>Agrégation</th><th>Formule / remarque</th></tr>
      ${typ.variables.map((v) => `<tr><td>${esc(v.name)}</td><td>${esc(v.unit || "")}</td><td>${esc({ measured: "mesurée", estimated: "estimée", status: "état" }[v.kind] || v.kind || "")}${v.optional === "True" ? " (optionnelle)" : ""}</td><td>${esc(v.agg || "")}</td><td>${esc(v.formula || "")}</td></tr>`).join("")}</table>`;
  }

  // ------------------------------------------------------------------ h. site detail
  function siteMachines(site) {
    return Object.entries(contract.machines).filter(([, i]) => i.site === site).map(([m]) => m);
  }
  function plotVars(m) {
    const vars = Object.entries(info(m).variables || {}).filter(([v, s]) => s.unit !== "bool");
    const byUnit = {};
    for (const [v, s] of vars) (byUnit[s.unit] = byUnit[s.unit] || []).push(v);
    const pref = ["degC", "L/min", "W", "ratio", "V", "m/s2"];
    const u = pref.find((x) => byUnit[x]) || Object.keys(byUnit)[0];
    return { unit: u, vars: byUnit[u] || [] };
  }
  function renderSite() {
    $("site-tabs").innerHTML = ["site1", "site2", "site3"]
      .map((s) => `<button data-s="${s}" class="${s === siteSel ? "on" : ""}">${s}${s === "site3" ? " · SIMULÉ" : ""}</button>`)
      .join("") + `<span class="tile-row" style="margin-left:16px">${onlineLine(siteSel)} ${siteSel !== "site3" ? modeBadge(siteSel) : ""}</span>`;
    const grid = $("site-grid");
    const ms = siteMachines(siteSel);
    if (grid.dataset.site !== siteSel) {
      grid.dataset.site = siteSel;
      for (const k of Object.keys(charts)) if (k.startsWith("mc-")) destroyChart(k);
      grid.innerHTML = ms.map((m) => `<div class="panel mcard" id="mc-${m}"><div class="hd"></div><div class="vals"></div><div class="legend-line"></div><div class="plot-area" id="mp-${m}"></div></div>`).join("");
    }
    for (const m of ms) {
      const el = $(`mc-${m}`);
      const x = M(m);
      const i = info(m);
      el.querySelector(".hd").innerHTML = `<b>${esc(m)}</b><span class="muted">${esc(i.type)}${i.variant ? " · " + esc(i.variant) : ""}</span>
        <span><i class="dot ${x.online ? "on" : x.online === false ? "off" : ""}"></i>${x.online ? "en ligne" : x.online === false ? "hors ligne" : ""}</span>
        <span class="muted">${x.latest ? "seq " + esc(x.latest.seq) + " · " + S.ago(x.latest.rx, state.now) : ""}</span>`;
      const vals = Object.keys(i.variables || {})
        .map((v) => {
          const s = val(m, v);
          if (s === null && (i.variables[v].optional || (m === "pump_2" && v === "flow_rate"))) return `<span>${esc(v)} <span class="muted">n/a</span></span>`;
          return `<span>${esc(v)} <b>${s === null ? '<span class="wait">—</span>' : esc(s)}</b> ${tags(m, v)}</span>`;
        })
        .join("");
      el.querySelector(".vals").innerHTML = x.latest || Object.values(i.shared || {}).length ? vals : WAIT;
      const pv = plotVars(m);
      el.querySelector(".legend-line").innerHTML = pv.vars.map((v, k) => `<span><i style="background:${palette(k)}"></i>${esc(v)}${v === "Q_cold" ? " (émulé, loi COP)" : kindOf(m, v) === "estimated" ? " (estimé)" : ""}</span>`).join("") + `<span>${esc(S.UNIT[pv.unit] !== undefined ? S.UNIT[pv.unit] : pv.unit || "")}</span>`;
    }
  }
  $("site-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-s]");
    if (b) {
      siteSel = b.dataset.s;
      renderSite();
      chartsDirty = true;
    }
  });

  // ------------------------------------------------------------------ charts (uPlot)
  const charts = {};
  let chartsDirty = true;
  function palette(k) {
    return [css("--ink"), "#d07a3a", "#4f9ad6", "#5fb37f", css("--caution"), css("--sim")][k % 6];
  }
  function size(el) {
    return { width: Math.max(160, el.clientWidth), height: Math.max(80, el.clientHeight) };
  }
  function axis() {
    return { stroke: css("--ink-2"), grid: { stroke: css("--grid"), width: 1 }, ticks: { stroke: css("--grid") }, font: "14px Barlow, system-ui, sans-serif" };
  }
  function destroyChart(id) {
    if (charts[id] && charts[id].u) charts[id].u.destroy();
    delete charts[id];
  }
  /** spec: {series: [{label, stroke, width, dash, points}], data: [x, ...ys], y: [lo, hi] | null, bands, xTime} */
  function draw(id, el, spec) {
    if (!el) return;
    const sig = spec.series.map((s) => s.label + s.stroke).join("|");
    let c = charts[id];
    if (c && (c.sig !== sig || c.el !== el)) {
      destroyChart(id);
      c = null;
    }
    const empty = !spec.data[0].length;
    let w = el.querySelector(".wait");
    if (empty) {
      if (!w) el.insertAdjacentHTML("beforeend", `<span class="wait">${S.WAIT}</span>`);
    } else if (w) w.remove();
    if (!c) {
      const fmtT = (u, splits) => splits.map((t) => new Date(t * 1000).toLocaleTimeString("fr-FR", { hour12: false, hour: "2-digit", minute: "2-digit", second: spec.xTime === "min" ? undefined : "2-digit" }));
      const u = new uPlot(
        {
          ...size(el),
          legend: { show: false },
          cursor: { show: false },
          scales: { x: { time: true }, y: spec.y ? { range: () => spec.y } : { auto: true } },
          axes: [Object.assign(axis(), { values: fmtT, space: 90, grid: { show: false } }, spec.noX ? { show: false, size: 0 } : {}),
            Object.assign({ size: spec.yFmt ? 70 : 54 }, axis(), spec.yFmt ? { values: (u, sp) => sp.map(spec.yFmt) } : {})],
          series: [{}, ...spec.series.map((s) => Object.assign({ width: 2, points: { show: false }, spanGaps: spec.spanGaps !== false }, s))],
          bands: spec.bands || [],
        },
        spec.data,
        el,
      );
      c = charts[id] = { u, el, sig };
      new ResizeObserver(() => {
        if (el.clientWidth > 0 && charts[id] === c) u.setSize(size(el));
      }).observe(el);
    } else {
      if (spec.y) c.u.scales.y.range = () => spec.y;
      c.u.setData(spec.data);
    }
  }
  function windowed(ring, from) {
    if (!ring) return { t: [], rows: [] };
    let i = 0;
    while (i < ring.t.length && ring.t[i] < from) i++;
    return { t: ring.t.slice(i), rows: ring.rows.slice(i) };
  }
  function lastT() {
    let t = 0;
    for (const r of Object.values(rings)) if (r.t.length) t = Math.max(t, r.t[r.t.length - 1]);
    return t || Date.now() / 1000;
  }
  function constLine(ts, v) {
    return ts.map(() => v);
  }

  function updateCharts() {
    if (!contract || !state) return;
    const from = lastT() - WINDOW_S;
    if (screen === "vue") {
      const h = windowed(rings.tank_hot_1, from);
      const ymax = contract.control.T_max_mpc || 55;
      draw("ov1", $("tile-site1-plot"), {
        series: [{ label: "T_top", stroke: css("--ink"), width: 2.5 }, { label: "T_bot", stroke: "#4f9ad6", width: 1.5 }, { label: "55", stroke: css("--warning"), width: 1.5, dash: [8, 6] }],
        data: [h.t, S.column(h, "T_top"), S.column(h, "T_bot"), constLine(h.t, ymax)],
      });
      const c = windowed(rings.tank_cold_1, from), d = windowed(rings.meter_in_2, from);
      const ts2 = [...new Set([...c.t, ...d.t])].sort((x, y) => x - y);
      const at = (r, v) => {
        const mp = new Map(r.t.map((x, k) => [x, r.rows[k]]));
        return ts2.map((x) => (mp.has(x) && S.isNum(mp.get(x)[v]) ? mp.get(x)[v] : null));
      };
      draw("ov2", $("tile-site2-plot"), {
        series: [{ label: "T_cold", stroke: "#4f9ad6", width: 2.5 }, { label: "T_drive", stroke: css("--ink"), width: 1.5 }],
        data: [ts2, at(c, "T_cold"), at(d, "T_supply")],
      });
      const r1 = windowed(rings.tank_hot_1, from), r3 = windowed(rings.twin_tank_hot_1, from);
      const ts3 = [...new Set([...r1.t, ...r3.t])].sort((x, y) => x - y);
      const at3 = (r) => {
        const mp = new Map(r.t.map((x, k) => [x, r.rows[k]]));
        return ts3.map((x) => (mp.has(x) && S.isNum(mp.get(x).T_top) ? mp.get(x).T_top : null));
      };
      draw("ov3", $("tile-site3-plot"), {
        series: [{ label: "réel", stroke: css("--ink"), width: 2 }, { label: "jumeau", stroke: css("--sim"), width: 2, dash: [6, 4] }],
        data: [ts3, at3(r1), at3(r3)],
      });
    }
    if (screen === "ia") {
      const r = windowed(rings.tank_hot_1, from);
      const ymax = contract.control.T_max_mpc || 55;
      draw("ttop", $("plot-ttop"), {
        series: [
          { label: "T_top", stroke: css("--ink"), width: 3 },
          { label: "T_upper", stroke: "#d07a3a", width: 1.5 },
          { label: "T_lower", stroke: "#b8925f", width: 1.5 },
          { label: "T_bot", stroke: "#4f9ad6", width: 1.5 },
          { label: "55", stroke: css("--warning"), width: 2, dash: [8, 6] },
        ],
        data: [r.t, S.column(r, "T_top"), S.column(r, "T_upper"), S.column(r, "T_lower"), S.column(r, "T_bot"), constLine(r.t, ymax)],
        y: [20, ymax + 7],
      });
      const rs = ACT.map((m) => windowed(rings[m], from));
      // the union of time stamps of the 4 actuators (each its own 5 s grid)
      const ts = [...new Set(rs.flatMap((x) => x.t))].sort((a, b) => a - b);
      const cols = rs.map((x) => {
        const map = new Map(x.t.map((t, k) => [t, x.rows[k]]));
        return ts.map((t) => (map.has(t) && S.isNum(map.get(t).duty) ? map.get(t).duty * 100 : null));
      });
      draw("duty", $("plot-duty"), {
        series: ACT.map((m, k) => ({ label: m, stroke: palette(k), width: 2 })),
        data: [ts, ...cols],
        y: [0, 100],
      });
    }
    if (screen === "jumeau") {
      for (const [t, v] of twinCards()) {
        const real = contract.machines[t].twin_of;
        const rr = windowed(rings[real], from), rt = windowed(rings[t], from), rg = windowed(rings["gap:" + t], from);
        const ts = [...new Set([...rr.t, ...rt.t])].sort((a, b) => a - b);
        const col = (r) => {
          const mp = new Map(r.t.map((x, k) => [x, r.rows[k]]));
          return ts.map((x) => (mp.has(x) && S.isNum(mp.get(x)[v]) ? mp.get(x)[v] : null));
        };
        const series = [
          { label: "réel", stroke: css("--ink"), width: 2 },
          { label: "jumeau", stroke: css("--sim"), width: 2, dash: [6, 4] },
        ];
        draw(`tw-${t}-${v}`, $(`tp-${t}-${v}`), { series, data: [ts, col(rr), col(rt)] });
        const cq = $(`tq-${t}-${v}`);
        const cc = ((state.cusum || {})[t] || {})[v];
        if (cq && cc) {
          const sc = S.column(rg, "cusum:" + v);
          draw(`twq-${t}-${v}`, cq, {
            series: [
              { label: "CUSUM", stroke: css("--caution"), width: 2 },
              { label: "seuil", stroke: css("--warning"), width: 1.5, dash: [8, 6] },
              { label: "levée", stroke: css("--ink-2"), width: 1, dash: [3, 5] },
            ],
            data: [rg.t, sc, constLine(rg.t, cc.threshold), constLine(rg.t, cc.threshold / 2)],
            y: [0, cc.threshold * 1.6],
            noX: true,
          });
        }
      }
    }
    if (screen === "tuyau") {
      const ss = realSettlements().slice().reverse().filter((s) => S.isNum(s.e_sent_kwh));
      const ts = ss.map((s) => s.period_start);
      const sent = ss.map((s) => s.e_sent_kwh);
      const lo = ss.map((s) => s.e_sent_kwh * (1 - s.tolerance_pct / 100));
      const hi = ss.map((s) => s.e_sent_kwh * (1 + (s.margin_pct || 0) / 100));
      const rec = ss.map((s) => (s.status === "mismatch" ? null : s.e_received_kwh));
      const bad = ss.map((s) => (s.status === "mismatch" ? s.e_received_kwh : null));
      // a hole of more than 2 periods (stack stopped): break the lines instead of joining them
      for (let k = ss.length - 1; k > 0; k--) {
        const per = (ss[k].period_end - ss[k].period_start) || 60;
        if (ts[k] - ts[k - 1] > 2 * per) {
          for (const arr of [ts, hi, lo, sent, rec, bad]) arr.splice(k, 0, arr === ts ? ts[k - 1] + per : null);
        }
      }
      draw("settle", $("plot-settle"), {
        series: [
          { label: "haut", stroke: "transparent", width: 0 },
          { label: "bas", stroke: "transparent", width: 0 },
          { label: "envoyé", stroke: css("--ink"), width: 2.5, points: { show: true, size: 7 } },
          { label: "reçu", stroke: "#4f9ad6", width: 0, points: { show: true, size: 11, fill: "#4f9ad6" } },
          { label: "écart", stroke: css("--warning"), width: 0, points: { show: true, size: 14, fill: css("--warning") } },
        ],
        data: [ts, hi, lo, sent, rec, bad],
        bands: [{ series: [1, 2], fill: css("--grid") + "cc" }],
        xTime: "min",
        yFmt: (v) => S.num(v, 4),
        spanGaps: false,
      });
    }
    if (screen === "site") {
      for (const m of siteMachines(siteSel)) {
        const pv = plotVars(m);
        let r = windowed(rings[m], from);
        if (info(m).shared && pv.vars.some((v) => info(m).shared[v])) {
          // shared sensor (pump_1.flow_rate = meter_out_1.flow): plot the source's signed values
          const src = info(m).shared[pv.vars.find((v) => info(m).shared[v])].split(".");
          const rs = windowed(rings[src[0]], from);
          r = { t: rs.t, rows: rs.rows.map((x) => ({ [pv.vars[0]]: x[src[1]] })) };
        }
        const scale = pv.unit === "ratio" ? 100 : 1;
        draw("mc-" + m, $(`mp-${m}`), {
          series: pv.vars.map((v, k) => ({ label: v, stroke: palette(k), width: 2, dash: siteSel === "site3" ? [6, 4] : undefined })),
          data: [r.t, ...pv.vars.map((v) => S.column(r, v, scale))],
        });
      }
    }
  }
  setInterval(() => {
    if (chartsDirty) {
      chartsDirty = false;
      updateCharts();
    }
  }, 1000);

  // ------------------------------------------------------------------ render loop
  function render() {
    if (!contract || !state) {
      renderFeed();
      return;
    }
    renderFeed();
    renderTicker();
    try {
      ({ vue: renderOverview, preuve: renderProof, tuyau: renderSettle, alertes: renderAlerts, ia: renderAI, jumeau: renderTwin, machines: renderAAS, site: renderSite })[screen]();
    } catch (e) {
      console.error(e);
    }
    chartsDirty = true;
  }
  setInterval(() => {
    $("clock").textContent = new Date().toLocaleTimeString("fr-FR", { hour12: false });
  }, 500);

  show(screen);
  connect();
})();
