/* ARGONAUTS dashboard: WebSocket client + the 8 screens. Read-only: the page never sends
   anything to the plant. Every string from the feed goes through esc() (HTML) or into a
   text attribute (tooltips) before display. */
(function () {
  "use strict";
  const S = window.ArgoStore;
  const NB = S.NB;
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
  let sel = null; // node selected on the map: site1 | site2 | site3 | pipe | gw | hedera
  const seenRows = new Set();
  const seenEvents = new Set();
  const siteEvents = []; // board transitions seen by this page (timeline)
  const prevStatus = {};
  const dismissed = new Set();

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

  // ------------------------------------------------------------------ navigation, theme, tooltips
  function show(name) {
    screen = SCREENS.includes(name) ? name : "vue";
    for (const sec of document.querySelectorAll(".screen")) sec.hidden = sec.dataset.screen !== screen;
    for (const a of document.querySelectorAll("#nav a")) a.classList.toggle("on", a.getAttribute("href") === "#" + screen);
    render();
    for (const c of Object.values(charts)) if (c.u) c.u.setSize(size(c.el));
  }
  window.addEventListener("hashchange", () => show(location.hash.slice(1)));

  function themeLabel() {
    $("theme").textContent = document.documentElement.dataset.theme === "dark" ? "thème clair" : "thème sombre";
  }
  $("theme").addEventListener("click", () => {
    const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = t;
    try {
      localStorage.setItem("argo-theme", t);
    } catch (e) {
      /* private window: the switch still works for this page */
    }
    themeLabel();
    for (const k of Object.keys(charts)) destroyChart(k); // colours are baked into the canvases
    chartsDirty = true;
    render();
  });
  themeLabel();

  // one tooltip for every element with data-tip (text only, never HTML)
  const tipEl = $("tip");
  function placeTip(e) {
    const w = tipEl.offsetWidth, h = tipEl.offsetHeight;
    let x = e.clientX + 14, y = e.clientY + 16;
    if (x + w > innerWidth - 8) x = e.clientX - w - 14;
    if (y + h > innerHeight - 8) y = e.clientY - h - 12;
    tipEl.style.left = Math.max(8, x) + "px";
    tipEl.style.top = Math.max(8, y) + "px";
  }
  document.addEventListener("pointerover", (e) => {
    const t = e.target.closest && e.target.closest("[data-tip]");
    if (!t || !t.dataset.tip) return;
    tipEl.textContent = t.dataset.tip;
    tipEl.hidden = false;
    placeTip(e);
  });
  document.addEventListener("pointermove", (e) => {
    if (!tipEl.hidden) placeTip(e);
  });
  document.addEventListener("pointerout", (e) => {
    const t = e.target.closest && e.target.closest("[data-tip]");
    if (t && !(e.relatedTarget && t.contains(e.relatedTarget))) tipEl.hidden = true;
  });

  // ------------------------------------------------------------------ helpers
  const M = (m) => (state && state.machines[m]) || {};
  const L = (m) => (M(m).latest && M(m).latest.values) || null;
  const info = (m) => contract.machines[m] || {};
  const unitOf = (m, v) => ((info(m).variables || {})[v] || {}).unit;
  const kindOf = (m, v) => ((info(m).variables || {})[v] || {}).kind;
  function val(m, v, digits) {
    const x = S.value(state, contract, m, v);
    return S.fmt(x.v, unitOf(m, v), digits);
  }
  function kpi(label, value, note, cls) {
    return `<div class="kpi"><span class="k">${esc(label)}</span><span class="v ${cls || ""}">${value === null ? WAIT : esc(value)}</span>${note ? `<span class="n">${note}</span>` : ""}</div>`;
  }
  function badge(text, tone, fill) {
    return `<span class="badge ${fill ? "fill " : ""}tone-${tone}">${esc(text)}</span>`;
  }
  function verdictFr(v) {
    return S.VERDICT_FR[v] || v;
  }
  function modeBadge(site) {
    const md = state.sites[site] && state.sites[site].mode.mode;
    if (!md) return `<span class="tag">mode : ${S.WAIT}</span>`;
    const x = S.MODE_FR[md] || { text: md, tone: "muted" };
    const o = S.siteOnline(state, contract, site);
    if (md === "safe" && !(o.known && o.on === 0)) {
      const trip = state.sites[site].mode.trip;
      return badge(`SAFE · ${S.TRIP_FR[trip] || trip || "arrêt de sécurité"}`, "warning", true) +
        ` <span class="muted">tout à 0, verrouillé jusqu'au reset</span>`;
    }
    if (o.known && o.on === 0) {
      const last = S.siteLastSeen(state, contract, site);
      return badge(`STM32 injoignable (dernier mode : ${x.text})`, "warning") + (last ? ` <span class="muted">dernière valeur ${S.ago(last, state.now)}</span>` : "");
    }
    return badge("STM32 : " + x.text, x.tone, x.tone !== "ok");
  }
  function onlineLine(site) {
    const o = S.siteOnline(state, contract, site);
    if (!o.known) return `<span class="tag">${S.WAIT}</span>`;
    const all = o.on === o.total;
    return `<span><i class="dot ${o.on === 0 ? "off" : all ? "on" : ""}"></i>${o.on === 0 ? "HORS LIGNE" : "en ligne"} ${o.on}/${o.total} machines</span>`;
  }
  /** "il y a 40 s" when the site is offline (its values are the last ones received), else null. */
  function staleAgo(site) {
    if (S.siteStatus(state, contract, site) !== "offline") return null;
    const last = S.siteLastSeen(state, contract, site);
    return last ? S.ago(last, state.now) : "";
  }
  function tempColor(t) {
    return S.heatColor(t) || "var(--panel-2)";
  }
  function socBar(m, cls) {
    const v = S.soc(info(m), L(m), contract);
    if (v === null) return `<div class="socbar"><b class="wait">SOC : ${S.WAIT}</b></div>`;
    return `<div class="socbar ${cls}"><i style="width:${(v * 100).toFixed(1)}%"></i><b>SOC ${S.num(v * 100, 0)}${NB}%</b></div>`;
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
  function hashscanUrl(h, verifyRow) {
    if (verifyRow && verifyRow.hashscan) return verifyRow.hashscan;
    return h && h.seq !== undefined && h.seq !== null ? S.hashscanTopic(contract) : null;
  }
  function hashscan(h, verifyRow) {
    const url = hashscanUrl(h, verifyRow);
    const seq = h ? h.seq : verifyRow && verifyRow.hedera_seq;
    if (url) return `<a href="${esc(url)}" target="_blank" rel="noopener">HashScan${NB}#${esc(seq)}</a>`;
    if (seq !== undefined && seq !== null) return `#${esc(seq)}`;
    return `<span class="muted">—</span>`;
  }
  function realSettlements() {
    return (state.settlements || []).filter((s) => s.type !== "settlement_sim" && s.pipe === "pipe_12" && s.status);
  }
  function lastAnchored() {
    return (state.batches || []).find((b) => b.site !== "site3" && b.state === "anchored");
  }
  function alpha(c, a) {
    const m = /^#([0-9a-f]{6})$/i.exec(c);
    if (!m) return c;
    const n = parseInt(m[1], 16);
    return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  }
  function setText(id, text) {
    const el = $(id);
    if (el && el.textContent !== text) el.textContent = text;
  }
  function setTip(el, text) {
    if (el && el.dataset.tip !== text) el.dataset.tip = text;
  }

  // ------------------------------------------------------------------ header
  function renderFeed() {
    const el = $("feed");
    if (!wsUp) {
      el.textContent = "Hors ligne";
      el.className = "pill down";
      setTip(el, "Serveur du tableau de bord injoignable : reconnexion…");
      return;
    }
    if (!state || !contract) return;
    const f = state.feed;
    const age = S.ago(f.last_msg, state.now);
    const ctr = `Contrat v${contract.version} · empreinte ${String(contract.hash || "").slice(0, 12)}…`;
    if (f.mode === "nats") {
      el.textContent = "En direct";
      el.className = "pill live";
      setTip(el, `NATS en direct (utilisateur en lecture seule) · dernier message ${age}\n${ctr}`);
    } else if (f.mode === "sqlite") {
      el.textContent = "Base locale";
      el.className = "pill degraded";
      setTip(el, `NATS silencieux${f.nats ? "" : " (déconnecté)"} : dernières valeurs de la base locale${age ? " · dernier message " + age : ""}\n${ctr}`);
    } else {
      el.textContent = f.nats ? "Connecté, en attente" : "NATS non connecté";
      el.className = "pill " + (f.nats ? "degraded" : "down");
      setTip(el, (f.nats ? "NATS connecté : " + S.WAIT : `NATS non connecté${f.nats_error ? " (" + f.nats_error + ")" : ""}`) + "\n" + ctr);
    }
  }
  /** Newest raised alert of the last 20 s, one line; otherwise a calm line (same height). */
  function renderBanner() {
    const b = $("banner");
    const a = (state.alerts || [])
      .filter((x) => x.state !== "cleared" && x.severity !== "info" && x.settlement_type !== "settlement_sim" && state.now - (x.ts || 0) < 20000)
      .sort((x, y) => (y.ts || 0) - (x.ts || 0))[0];
    const key = a ? `${a.type}:${a.ts}` : null;
    if (a && !dismissed.has(key)) {
      b.className = "banner tone-" + S.alertTone(a);
      b.innerHTML = `<time>${S.time(a.ts)}</time><span class="txt">${esc(S.alertText(a, contract))}</span><button type="button" aria-label="Masquer" data-k="${esc(key)}">masquer</button>`;
      setTip(b, S.alertTech(a));
    } else {
      b.className = "banner calm";
      const n = (state.active || []).length;
      b.innerHTML = `<span class="txt">${n ? `${n} alerte${n > 1 ? "s" : ""} en cours : voir l'écran Alertes` : "Aucune nouvelle alerte"}</span>`;
      setTip(b, "");
    }
    const n = (state.active || []).length;
    $("nav-alerts").hidden = n === 0;
    $("nav-alerts").textContent = n;
  }
  $("banner").addEventListener("click", (e) => {
    const k = e.target.closest("button[data-k]");
    if (k) {
      dismissed.add(k.dataset.k);
      renderBanner();
    }
  });

  // ------------------------------------------------------------------ a. overview: map
  const NODE_NAME = { site1: "site1 (chaleur)", site2: "site2 (froid)", site3: "site3 (jumeau)", pipe: "le tuyau 1 → 2", gw: "la passerelle", hedera: "Hedera" };
  const NODE_LINK = { site1: "#site", site2: "#site", site3: "#site", pipe: "#tuyau", gw: "#alertes", hedera: "#preuve" };
  const NODE_SCREEN = { site1: "Détail par site", site2: "Détail par site", site3: "Détail par site", pipe: "Tuyau & règlement", gw: "Alertes", hedera: "Preuve" };
  function hexagon(cx, cy, r) {
    const p = [];
    for (let k = 0; k < 6; k++) p.push(`${(cx + r * Math.cos((Math.PI / 3) * k)).toFixed(1)},${(cy + r * Math.sin((Math.PI / 3) * k)).toFixed(1)}`);
    return p.join(" ");
  }
  function siteNode(id, x, sub, cap) {
    const layers = [0, 1, 2, 3].map((k) => `<rect class="layer" id="ly-${id}-${k}" x="${x + 20}" y="${36 + 35 * k}" width="56" height="35" />`).join("");
    return `<g class="node" id="n-${id}" data-node="${id}" tabindex="0" role="button" aria-label="${id}">
      <rect class="halo" x="${x - 7}" y="7" width="254" height="194" rx="18" />
      <rect class="shape" x="${x}" y="14" width="240" height="180" rx="14" />
      ${layers}<rect x="${x + 20}" y="36" width="56" height="140" rx="4" fill="none" stroke="var(--grid)" stroke-width="2" />
      <text class="t-title" x="${x + 94}" y="50">${id}</text>
      <text class="t-small" x="${x + 94}" y="72">${sub}</text>
      <text class="t-big" id="v-${id}" x="${x + 94}" y="114">—</text>
      <text class="t-small" id="c-${id}" x="${x + 94}" y="138">${cap}</text>
      <text class="t-small" id="s-${id}" x="${x + 94}" y="162"></text>
      <text class="t-small" id="m-${id}" x="${x + 94}" y="184"></text>
    </g>`;
  }
  function buildMap() {
    const svg = $("map");
    if (svg.dataset.built) return;
    svg.dataset.built = "1";
    svg.innerHTML = `
      <path class="link" id="lk-site1" d="M270,170 L397,232" />
      <path class="link" id="lk-site2" d="M600,170 L473,232" />
      <path class="link" id="lk-site3" d="M140,252 L397,243" />
      <path class="link anchor" d="M490,250 L889,250" />
      <text class="t-proof" x="690" y="240" text-anchor="middle">ancrage des preuves</text>
      <g class="pipe" id="pipe12" data-node="pipe" tabindex="0" role="button" aria-label="tuyau 1 vers 2">
        <path class="pipe-halo" d="M270,92 L600,92" />
        <path class="pipe-body" d="M276,92 L594,92" />
        <path class="particles" id="particles" d="M276,92 L594,92" />
        <text class="t-small" x="435" y="40" text-anchor="middle">Tuyau 1 → 2 · eau chaude</text>
        <text class="t-mid" id="p-label" x="435" y="70" text-anchor="middle">—</text>
        <text class="t-mid" id="p-flow" x="435" y="124" text-anchor="middle"></text>
        <text class="t-small" id="p-settle" x="435" y="148" text-anchor="middle"></text>
      </g>
      ${siteNode("site1", 30, "chaleur", "haut de cuve")}
      ${siteNode("site2", 600, "froid", "eau froide")}
      <path class="link virt" d="M110,196 L110,229" />
      <text class="t-sim" id="p13" x="124" y="216"></text>
      <g class="node hollow" id="n-site3" data-node="site3" tabindex="0" role="button" aria-label="site3, jumeau">
        <circle class="halo" cx="110" cy="268" r="46" />
        <circle class="shape" cx="110" cy="268" r="38" />
        <text class="t-sim" x="110" y="274" text-anchor="middle">≈</text>
        <text class="t-mid" x="160" y="276">site3 · jumeau</text>
        <text class="t-small" id="v-site3" x="160" y="298"></text>
        <text class="t-sim" id="s-site3" x="160" y="320"></text>
      </g>
      <g class="node" id="n-gw" data-node="gw" tabindex="0" role="button" aria-label="passerelle">
        <rect class="halo" x="374" y="206" width="122" height="74" rx="10" />
        <rect class="shape" x="397" y="214" width="76" height="46" rx="5" />
        <path d="M382,262 H488 L480,272 H390 Z" fill="var(--off)" />
        <text class="t-mid" x="435" y="296" text-anchor="middle">passerelle</text>
        <text class="t-small" id="g-sub" x="435" y="318" text-anchor="middle">vérifie chaque paquet</text>
      </g>
      <g class="node st-proof" id="n-hedera" data-node="hedera" tabindex="0" role="button" aria-label="Hedera">
        <polygon class="halo" points="${hexagon(925, 250, 44)}" />
        <polygon class="shape" points="${hexagon(925, 250, 36)}" />
        <text class="t-proof" x="925" y="256" text-anchor="middle">ℏ</text>
        <text class="t-mid" x="925" y="160" text-anchor="middle">Hedera</text>
        <text class="t-small" id="h-seq" x="925" y="182" text-anchor="middle"></text>
        <text class="t-small" id="h-age" x="925" y="204" text-anchor="middle"></text>
      </g>`;
    const pick = (e) => {
      const g = e.target.closest("[data-node]");
      if (!g || !svg.contains(g)) {
        sel = null;
      } else {
        sel = sel === g.dataset.node ? null : g.dataset.node;
        if (sel === "site1" || sel === "site2" || sel === "site3") siteSel = sel;
      }
      renderSelection();
    };
    svg.addEventListener("click", pick);
    svg.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        pick(e);
      }
    });
    $("map-legend").innerHTML = `
      <span><svg viewBox="0 0 22 14"><rect x="2" y="1" width="18" height="12" rx="3" fill="var(--panel-2)" stroke="var(--ok)" stroke-width="2"/></svg>carte physique</span>
      <span><svg viewBox="0 0 22 14"><circle cx="11" cy="7" r="5.5" fill="none" stroke="var(--ok)" stroke-width="2"/></svg>simulé par le jumeau</span>
      <span><svg viewBox="0 0 22 14"><path d="M1,7 H21" stroke="var(--ink-2)" stroke-width="2.5" stroke-dasharray="2 4" stroke-linecap="round"/></svg>lien actif</span>
      <span>contour : <b class="tone-ok">en ligne</b> · <b class="tone-muted">hors ligne</b> · <b class="tone-caution">mode local</b> · <b class="tone-warning">alerte</b></span>`;
  }
  function renderSelection() {
    for (const g of document.querySelectorAll("#map [data-node]")) g.classList.toggle("sel", g.dataset.node === sel);
    for (const f of document.querySelectorAll(".ov-charts .chart")) {
      f.classList.toggle("sel", !!sel && f.dataset.node === sel);
      f.classList.toggle("dim", !!sel && ["site1", "site2", "site3", "pipe"].includes(sel) && f.dataset.node !== sel);
    }
    for (const k of document.querySelectorAll(".kchip[data-node]")) k.classList.toggle("sel", !!sel && k.dataset.node === sel);
    $("map-hint").innerHTML = sel
      ? `<b>${esc(NODE_NAME[sel])}</b> sélectionné : ${["gw", "hedera"].includes(sel) ? "indicateur mis en avant en bas" : "sa courbe est mise en avant"} · <a href="${NODE_LINK[sel]}">${esc(NODE_SCREEN[sel])} →</a>`
      : "Cliquer un nœud pour mettre sa courbe en avant ; survoler pour le détail.";
  }

  /** Map element -> "alert" (red), from the active / recent alerts that concern it. */
  function nodeAlerts() {
    const now = state.now;
    const recent = (ms) => (a) => now - (a.ts || 0) < ms;
    const out = { site1: false, site2: false, site3: null, gw: false, pipe: false, hedera: false };
    for (const a of state.active || []) {
      if (a.type === "cutoff_tripped") out[a.site || "site1"] = true;
      if (a.type === "safety_trip" && a.site in out) out[a.site] = true;
      if (a.type === "twin_divergence") out.site3 = "alert";
      if (a.type === "twin_drift" && out.site3 !== "alert") out.site3 = "drift";
    }
    for (const a of (state.alerts || []).filter(recent(30000))) {
      if (a.type === "security_reject") {
        out.gw = true;
        if (a.site in out) out[a.site] = true;
      }
    }
    if ((state.alerts || []).some((a) => a.type === "config_rejected" && now - (a.ts || 0) < 60000)) out.gw = true;
    const last = realSettlements()[0];
    out.pipe = !!(last && last.status === "mismatch");
    out.hedera = (state.verify_meta || {}).verdict === "TAMPERED";
    return out;
  }
  function nodeClass(el, st) {
    for (const c of ["st-online", "st-offline", "st-local", "st-alert", "st-proof"]) el.classList.toggle(c, c === "st-" + st);
  }
  function siteNodeUpdate(site, tank, vars, colorFn, valueVar, alerts) {
    const g = $("n-" + site);
    const st = S.siteStatus(state, contract, site);
    nodeClass(g, alerts[site] || st === "safe" ? "alert" : st === "unknown" ? "offline" : st);
    const v = L(tank);
    vars.forEach((name, k) => {
      const x = v ? v[name] : null;
      $(`ly-${site}-${k}`).setAttribute("fill", colorFn(x) || "var(--panel-2)");
    });
    const big = v && S.isNum(v[valueVar]) ? S.fmt(v[valueVar], "degC") : "—";
    setText("v-" + site, big);
    const md = ((state.sites[site] || {}).mode || {}).mode;
    const stale = staleAgo(site);
    setText("c-" + site, stale !== null ? "dernière valeur" : site === "site1" ? "haut de cuve" : "eau froide");
    setText("s-" + site, { online: "● en ligne", local: "● mode local", safe: "● SAFE", offline: "● hors ligne", unknown: S.WAIT.split(" ")[0] + "…" }[st]);
    setText("m-" + site, stale !== null ? stale : md ? (S.MODE_FR[md] || { text: md }).text.split(" (")[0] : "");
    const o = S.siteOnline(state, contract, site);
    const lines = [`${site} · carte physique (STM32) · ${o.on}/${o.total} machines en ligne`];
    if (md) lines.push(`mode : ${(S.MODE_FR[md] || { text: md }).text}`);
    if (stale !== null) lines.push(`HORS LIGNE : dernière valeur ${stale}`);
    for (const [m, i] of Object.entries(contract.machines)) {
      if (i.site !== site) continue;
      const vals = Object.keys(i.variables || {}).map((x) => {
        const s = val(m, x);
        return s === null ? null : `${S.varLabel(x)} ${s}`;
      }).filter(Boolean);
      if (vals.length) lines.push(`${S.machineLabel(contract, m)} (${m}) : ${vals.join(", ")}`);
    }
    if (site === "site1") {
      const cut = L("heater_1") ? L("heater_1").cutoff_tripped : undefined;
      lines.push(`thermostat de sécurité KSD301 : ${cut === undefined ? S.WAIT : cut ? "OUVERT (chauffage coupé)" : "fermé"} (coupe seul à 60${NB}°C)`);
    }
    if (site === "site2") lines.push("Q_cold : chiller à absorption émulé (loi COP), pas le froid du module Peltier");
    lines.push("Cliquer : mettre la courbe en avant");
    setTip(g, lines.join("\n"));
  }
  function updateMap() {
    buildMap();
    const al = nodeAlerts();
    siteNodeUpdate("site1", "tank_hot_1", ["T_top", "T_upper", "T_lower", "T_bot"], S.heatColor, "T_top", al);
    // the cold tank is one mixed volume: the 4 cells show the same temperature
    siteNodeUpdate("site2", "tank_cold_1", ["T_cold", "T_cold", "T_cold", "T_cold"], S.coldColor, "T_cold", al);

    // pipe 1 -> 2
    const mo = L("meter_out_1"), mi = L("meter_in_2");
    const q1 = S.pipeHeat(info("meter_out_1"), mo), q2 = S.pipeHeat(info("meter_in_2"), mi);
    const below = (M("meter_out_1").latest || {}).below_range || [];
    const flow = mo && S.isNum(mo.flow) ? mo.flow : null;
    const off2 = S.siteStatus(state, contract, "site2") === "offline";
    setText("p-label", q1 === null ? S.WAIT : `${S.power(q1)} envoyés · ${q2 === null || off2 ? "? reçus" : S.power(q2) + " reçus"}`);
    setText("p-flow", flow === null ? "" : S.fmt(flow, "L/min", 2) + (below.length ? " (sous la plage)" : ""));
    const last = realSettlements()[0];
    const st = last ? S.SETTLE_FR[last.status] || { short: last.status } : null;
    const ps = $("p-settle");
    setText("p-settle", last ? `dernier règlement : ${st.short}${last.status === "mismatch" ? " (" + S.pct(last.loss_pct, 0) + ")" : ""}` : "");
    ps.setAttribute("class", "t-small" + (last && last.status === "mismatch" ? " t-alert" : ""));
    const pipe = $("pipe12");
    pipe.classList.toggle("alert", al.pipe);
    pipe.classList.toggle("idle", !(flow > 0.05));
    const part = $("particles");
    const dur = flow > 0.05 ? Math.max(0.25, Math.min(6, 0.9 / flow)) : 0;
    if (dur && Math.abs((+part.dataset.dur || 0) - dur) / dur > 0.1) {
      part.dataset.dur = dur;
      part.style.animationDuration = dur.toFixed(2) + "s";
    }
    setTip(pipe, [
      "Tuyau 1 → 2 (pipe_12), eau chaude, tuyau réel",
      `envoyé (meter_out_1) : ${q1 === null ? "—" : S.power(q1)} · aller ${val("meter_out_1", "T_supply") || "—"} · retour ${val("meter_out_1", "T_return") || "—"} · débit ${val("meter_out_1", "flow", 2) || "—"}`,
      `reçu (meter_in_2) : ${q2 === null ? "—" : S.power(q2)} · aller ${val("meter_in_2", "T_supply") || "—"} · retour ${val("meter_in_2", "T_return") || "—"}`,
      "chaleur = ṁ·c_p·(T_aller − T_retour) des valeurs signées",
      below.length ? "débit sous la plage du débitmètre (1,0 L/min)" : "",
      last ? `règlement ${S.period(last.period_start)} : ${st.short} · envoyé ${S.energy(last.e_sent_kwh)} · reçu ${S.energy(last.e_received_kwh)} · perte ${S.pct(last.loss_pct, 1)} (tolérance ${S.pct(last.tolerance_pct, 0)})` : "règlement : " + S.WAIT,
    ].filter(Boolean).join("\n"));
    $("lk-site1").classList.toggle("on", S.siteStatus(state, contract, "site1") !== "offline");
    $("lk-site2").classList.toggle("on", !off2);

    // site3, the twin
    const g3 = $("n-site3");
    const st3 = S.siteStatus(state, contract, "site3");
    nodeClass(g3, al.site3 === "alert" ? "alert" : al.site3 === "drift" ? "local" : st3 === "unknown" ? "offline" : st3);
    const worst = worstTwinGap();
    setText("v-site3", worst ? `écart max ${S.fmt(Math.abs(worst.g.diff), "degC", 2)}` : S.WAIT);
    setText("s-site3", `simulé · ${st3 === "offline" ? "arrêté" : st3 === "unknown" ? "…" : "en ligne"}${al.site3 === "alert" ? " · divergence" : al.site3 === "drift" ? " · dérive" : ""}`);
    $("lk-site3").classList.toggle("on", st3 === "online");
    const tw = L("twin_tank_hot_1");
    setTip(g3, [
      "site3 · jumeau numérique de site1 + site2 (SIMULÉ : prédictions, jamais dans les totaux réels)",
      tw ? `cuve chaude prédite (twin_tank_hot_1) : haut ${S.fmt(tw.T_top, "degC")}, bas ${S.fmt(tw.T_bot, "degC")}` : "",
      val("twin_tank_cold_1", "T_cold") ? `eau froide prédite (twin_tank_cold_1) : ${val("twin_tank_cold_1", "T_cold")}` : "",
      val("twin_chiller_1", "Q_cold") ? `froid produit prédit (twin_chiller_1.Q_cold, émulé loi COP) : ${val("twin_chiller_1", "Q_cold")}` : "",
      worst ? `plus grand écart : ${worst.g.real}.${worst.v} ${S.fmt(worst.g.diff, worst.g.unit, 2)} (seuil ${S.fmt(worst.g.threshold, worst.g.unit, 1)})` : "",
    ].filter(Boolean).join("\n"));
    const sims = (state.settlements || []).filter((s) => s.type === "settlement_sim" && s.status);
    const ls = sims[0];
    const p13 = $("p13");
    setText("p13", `tuyau virtuel${ls ? " · " + (S.SETTLE_FR[ls.status] || { short: ls.status }).short : ""}`);
    setTip(p13, ls ? `pipe_13 (settlement_sim) ${S.period(ls.period_start)} : ${ls.status} · envoyé ${S.energy(ls.e_sent_kwh)} · reçu (jumeau) ${S.energy(ls.e_received_kwh)} · perte ${S.pct(ls.loss_pct, 1)}\njamais compté dans les totaux réels` : "pipe_13 : tuyau virtuel vers le jumeau");

    // gateway
    const gw = $("n-gw");
    nodeClass(gw, al.gw ? "alert" : state.feed.mode === "nats" ? "online" : "offline");
    const nrej = Object.values(state.reject_counts || {}).reduce((a, b) => a + b, 0);
    setText("g-sub", al.gw ? "paquet ou contrat refusé" : "vérifie chaque paquet");
    setTip(gw, `Passerelle (portable) : vérifie la signature Ed25519 de chaque paquet, construit les périodes, les règlements et les ancre sur Hedera\n${nrej} paquet(s) rejeté(s) depuis le démarrage du tableau de bord${Object.entries(state.reject_counts || {}).map(([r, n]) => `\n · ${S.REJECT_FR[r] || r} : ${n}`).join("")}`);

    // Hedera
    const h = $("n-hedera");
    nodeClass(h, al.hedera ? "alert" : "proof");
    const b = lastAnchored();
    setText("h-seq", b && b.hedera ? `message #${b.hedera.seq}` : S.WAIT.split(" ")[0] + "…");
    setText("h-age", b && b.ts ? S.ago(b.ts, state.now) : "");
    const vm = state.verify_meta || {};
    setTip(h, `Hedera testnet, sujet ${(contract.hedera || {}).topic || "?"}\ndernière période ancrée : ${b ? `${b.batch}, racine ${String(b.root || "").slice(0, 16)}…, message #${(b.hedera || {}).seq}` : S.WAIT}\nvérificateur : ${vm.verdict ? verdictFr(vm.verdict) : "…"}${vm.ran_at ? " (" + S.ago(vm.ran_at, state.now) + ")" : ""}`);
  }
  function worstTwinGap() {
    const gaps = Object.entries(state.gaps || {}).flatMap(([tw2, vs]) => Object.entries(vs).map(([v, g]) => ({ tw: tw2, v, g })));
    return gaps.filter((x) => x.g.unit === "degC").sort((a, b) => Math.abs(b.g.diff) - Math.abs(a.g.diff))[0] || null;
  }

  // ------------------------------------------------------------------ a. overview: story, KPIs
  function siteTransitions() {
    for (const s of ["site1", "site2"]) {
      const st = S.siteStatus(state, contract, s);
      const p = prevStatus[s];
      if (p && p !== "unknown" && st !== "unknown" && p !== st) {
        siteEvents.push({ ts: state.now, site: s, to: st });
        if (siteEvents.length > 20) siteEvents.shift();
      }
      prevStatus[s] = st;
    }
  }
  function renderTimeline() {
    const ev = S.timeline(state, contract, siteEvents, 6);
    const first = seenEvents.size === 0;
    $("timeline").innerHTML = ev.length
      ? ev.map((e) => {
          const k = e.ts + e.text;
          const isNew = !first && !seenEvents.has(k);
          seenEvents.add(k);
          return `<li class="${isNew ? "new" : ""}" data-tip="${esc((e.tech ? e.tech + "\n" : "") + new Date(e.ts).toLocaleString("fr-FR"))}"><span class="d k-${esc(e.tone)}"></span><time>${S.time(e.ts)}</time><span class="x">${esc(e.text)}${e.link ? `<a href="${esc(e.link)}" target="_blank" rel="noopener">${esc(e.linkText || "lien")}${NB}↗</a>` : ""}</span></li>`;
        }).join("")
      : `<li><span class="d k-muted"></span><time></time><span class="x wait">${S.WAIT}</span></li>`;
  }
  function renderOptions() {
    const lg = ((state.planner || {}).log || []).slice(-1)[0];
    const plan = (state.plans || [])[0];
    const last = plan
      ? `Dernière décision : ${Object.entries(plan.machines).map(([m, x]) => `${S.ACT_FR[m] || S.machineLabel(contract, m)} ${S.fmt(x.value, "ratio")}`).join(", ")} · ${S.ago(plan.ts, state.now)}`
      : "";
    const o = lg && lg.options;
    if (o && o.costs && Object.keys(o.costs).length) {
      const xs = Object.entries(o.costs).sort((a, b) => a[1] - b[1]);
      const max = Math.max(...xs.map((x) => Math.abs(x[1]))) || 1;
      $("mpc-options").innerHTML = xs.map(([k, c]) => `<div class="opt ${k === o.chosen ? "chosen" : ""}"><span>${esc(k)}${k === o.chosen ? " ✓" : ""}</span><span class="bar"><i style="width:${Math.max(3, (Math.abs(c) / max) * 100).toFixed(1)}%"></i></span><span>${esc(S.num(c, 2))}</span></div>`).join("") +
        `<div class="note">coût plus bas = meilleur · ${esc(last)}</div>`;
    } else {
      $("mpc-options").innerHTML = `<div class="note wait">en attente des données du planificateur</div>${last ? `<div class="note">${esc(last)}</div>` : ""}`;
    }
  }
  function kchip(id, cls, node, label, value, note, tip, valueCls) {
    return `<div class="kchip ${cls}" id="${id}" ${node ? `data-node="${node}"` : ""} data-tip="${esc(tip)}"><span class="k">${esc(label)}</span><span class="v ${valueCls || ""}">${value === null ? WAIT : esc(value)}</span><span class="n">${note || "&nbsp;"}</span></div>`;
  }
  function renderKpis() {
    const out = [];
    for (const [m, site, label, cls] of [["tank_hot_1", "site1", "SOC chaud", "c-heat"], ["tank_cold_1", "site2", "SOC froid", "c-cold"]]) {
      const v = S.soc(info(m), L(m), contract);
      const stale = staleAgo(site);
      const formula = m === "tank_hot_1"
        ? `moyenne des 4 couches de la cuve chaude (${m}) entre ${info(m).params.T_in_min}${NB}°C (0${NB}%) et ${contract.control.T_max_mpc}${NB}°C (100${NB}%)`
        : `eau froide (${m}.T_cold) entre ${info(m).params.T_in_max}${NB}°C (0${NB}%) et ${info(m).params.T_min}${NB}°C (100${NB}%)`;
      out.push(kchip("k-" + m, cls, site, label, v === null ? null : S.num(v * 100, 0) + NB + "%", stale !== null ? `dernière valeur ${esc(stale)}` : "indicatif", `État de charge indicatif : ${formula}`, stale !== null ? "tone-muted" : ""));
    }
    // electric power of the real sites (heater + pumps + Peltier)
    const parts = [];
    let sum = 0, n = 0, est = [];
    for (const [m, i] of Object.entries(contract.machines)) {
      if (i.site === "site3") continue;
      for (const v of ["P_heater", "P_pump", "P_peltier"]) {
        if (!(i.variables || {})[v]) continue;
        const x = S.value(state, contract, m, v).v;
        if (!S.isNum(x)) continue;
        sum += x;
        n++;
        parts.push(`${S.machineLabel(contract, m)} (${m}.${v}) : ${S.power(x)}${kindOf(m, v) === "estimated" ? " (estimé)" : ""}`);
        if (kindOf(m, v) === "estimated") est.push(i.type === "pump" ? "pompes" : i.type === "chiller" ? "Peltier" : S.machineLabel(contract, m));
      }
    }
    const anyOff = ["site1", "site2"].some((s) => S.siteStatus(state, contract, s) === "offline");
    out.push(kchip("k-elec", "c-elec", null, "Puissance électrique", n ? S.power(sum) : null, anyOff ? "incomplète : une carte hors ligne" : est.length ? "dont estimé : " + esc([...new Set(est)].join(", ")) : "", "Somme des puissances électriques des sites réels :\n" + (parts.join("\n") || S.WAIT), anyOff ? "tone-muted" : ""));
    // MPC decisions
    const plan = (state.plans || [])[0];
    const lg = ((state.planner || {}).log || []).slice(-1)[0];
    out.push(kchip("k-mpc", "c-ai", null, "Décisions de l'IA (MPC)", state.plan_count ? String(state.plan_count) : plan ? "1" : null, plan ? "dernière " + esc(S.ago(plan.ts, state.now)) : "", plan ? `Plans reçus depuis le démarrage du tableau de bord : ${state.plan_count || 1}\ndernier : ${plan.plan_id}${lg ? `, résolu en ${S.num(lg.solve_s, 2)}${NB}s` : ""}` : "aucun plan reçu"));
    // last proof
    const vm = state.verify_meta || {};
    const b = lastAnchored();
    const url = b ? hashscanUrl(b.hedera, (state.verify || {})[b.batch]) : null;
    const ok = vm.verdict === "UNTOUCHED", bad = vm.verdict === "TAMPERED";
    out.push(kchip("k-proof", bad ? "c-warning" : "c-proof", "hedera", "Dernière preuve", vm.verdict ? (ok ? "INTACT ✓" : bad ? "FALSIFIÉ ✗" : verdictFr(vm.verdict)) : null,
      url ? `<a href="${esc(url)}" target="_blank" rel="noopener">HashScan #${esc(b.hedera.seq)}${NB}↗</a>` : "",
      `Le vérificateur recalcule les racines de Merkle de la base réelle et les compare à celles publiées sur Hedera${vm.ran_at ? "\nvérifié " + S.ago(vm.ran_at, state.now) : ""}${b ? "\ndernière période ancrée : " + b.batch : ""}${vm.error ? "\n" + vm.error : ""}`,
      ok ? "tone-ok" : bad ? "tone-warning" : ""));
    // rejected packets
    const nrej = Object.values(state.reject_counts || {}).reduce((a, c) => a + c, 0);
    const lastRej = (state.rejects || [])[0];
    out.push(kchip("k-rej", nrej ? "c-warning" : "c-ok", "gw", "Paquets rejetés", String(nrej), lastRej ? "dernier " + esc(S.ago(lastRej.ts, state.now)) : "depuis le démarrage", nrej ? Object.entries(state.reject_counts).map(([r, c]) => `${S.REJECT_FR[r] || r} : ${c}`).join("\n") + (lastRej ? `\ndernier : ${lastRej.kid} (${lastRej.reason})` : "") : "Aucun paquet rejeté par la passerelle", nrej ? "tone-warning" : ""));
    $("kpis").innerHTML = out.join("");
  }
  function renderOverview() {
    siteTransitions();
    updateMap();
    renderTimeline();
    renderOptions();
    renderKpis();
    renderSelection();
  }

  // ------------------------------------------------------------------ b. proof
  function renderProof() {
    const vm = state.verify_meta || {};
    const td = state.tamper_demo;
    const tampered = new Set(((td && td.failing) || []).map((f) => f.id));
    $("proof-verdict").innerHTML = `<span class="big ${vm.verdict === "TAMPERED" ? "tone-warning" : vm.verdict === "UNTOUCHED" ? "tone-ok" : "muted"}">${esc(vm.verdict ? verdictFr(vm.verdict) : "vérification…")}</span>
      <span class="muted">base réelle recalculée et comparée aux racines publiées sur Hedera${vm.ran_at ? " · " + S.ago(vm.ran_at, state.now) : ""}${vm.error ? " · " + esc(vm.error) : ""}</span>`;
    const rows = (state.batches || []).filter((b) => b.site !== "site3" && (b.state || Object.keys(b.records).length));
    let html = `<tr><th>Période</th><th>Site</th><th>Enreg.</th><th>Racine de Merkle</th><th>État</th><th>Hedera</th><th>Vérification</th></tr>`;
    for (const b of rows) {
      const x = S.STATE_FR[b.state] || { text: b.state || "en cours", tone: "muted" };
      const vr = (state.verify || {})[b.batch];
      let ver;
      if (!vr) ver = b.state === "anchored" ? `<span class="muted">vérification…</span>` : `<span class="muted">pas encore ancré</span>`;
      else if (vr.pending) ver = `<span class="muted">pas encore ancré</span>`;
      else if (vr.ok) ver = badge("INTACT", "ok");
      else ver = badge("FALSIFIÉ", "warning", true) + `<div class="muted" style="font-size:14px">${esc((vr.reasons || [])[0] || "")}</div>`;
      const n = b.n !== null && b.n !== undefined ? b.n : Object.keys(b.records).length;
      const isNew = !seenRows.has(b.batch + b.state);
      seenRows.add(b.batch + b.state);
      html += `<tr class="${tampered.has(b.batch) ? "hl" : ""} ${isNew && seenRows.size > rows.length ? "new" : ""}">
        <td>${S.period(b.period_start)}${b.warming_up ? ' <span class="tag">préchauffage</span>' : ""}</td><td>${esc(b.site)}</td><td>${esc(n)}</td>
        <td class="mono" title="${esc(b.root || "")}">${b.root ? esc(b.root.slice(0, 16)) + "…" : "—"}</td>
        <td>${badge(x.text, x.tone)}</td><td>${hashscan(b.hedera, vr)}</td><td>${ver}${tampered.has(b.batch) ? ' <span class="tone-warning" style="font-size:14px">← modifiée dans la COPIE : FALSIFIÉ</span>' : ""}</td></tr>`;
    }
    $("proof-table").innerHTML = rows.length ? html : `<tr><td>${WAIT}</td></tr>`;

    if (td) {
      const ok = td.original === "UNTOUCHED" && td.tampered === "TAMPERED";
      $("tamper-card").innerHTML = `<h2 class="label">Démo falsification (une COPIE de la base modifiée) · ${S.time(td.ts)}</h2>
        <div class="tamper"><div>Base réelle : ${badge(verdictFr(td.original) || "?", td.original === "UNTOUCHED" ? "ok" : "warning", true)}</div>
        <div style="margin-top:8px">Copie modifiée : <span class="big ${td.tampered === "TAMPERED" ? "tone-warning" : ""}">${esc(verdictFr(td.tampered) || "?")}</span></div></div>
        <div class="muted" style="margin-top:6px">${esc(td.changed || "")}</div>
        <ul class="list" style="margin-top:8px">${(td.failing || []).slice(0, 3).map((f) => `<li><span class="tone-warning">${esc(f.kind || "")}</span><span>${esc(f.id)} : ${esc((f.reasons || [])[0] || "")}</span></li>`).join("")}</ul>
        <div class="muted">${ok ? "Détecté : la racine recalculée ne correspond plus à celle publiée sur Hedera." : ""}</div>`;
    } else {
      $("tamper-card").innerHTML = `<h2 class="label">Démo falsification</h2><span class="muted">pas encore lancée (python scripts\\demo.py tamper) : la base réelle est vérifiée en continu ci-contre.</span>`;
    }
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
    return `<tr class="${s.status === "mismatch" ? "hl" : ""}"><td>${S.period(s.period_start)}</td><td>${esc(S.energy(s.e_sent_kwh) || "—")}</td>
      <td>${esc(S.energy(s.e_received_kwh) || "—")}</td><td class="${s.status === "mismatch" ? "tone-warning" : ""}">${esc(S.pct(s.loss_pct, 1) || "—")}</td>
      <td>${badge(x.text.split(" (")[0], x.tone === "start" ? "muted" : x.tone, x.tone === "warning")}</td><td>${s.hedera ? hashscan(s.hedera, (state.verify || {})[s.id]) : badge(p.text.split(" :")[0], p.tone)}</td></tr>`;
  }
  function renderSettle() {
    const real = realSettlements();
    const sims = (state.settlements || []).filter((s) => s.type === "settlement_sim" && s.status);
    const head = `<tr><th>Période</th><th>Envoyé</th><th>Reçu</th><th>Perte</th><th>Statut</th><th>Preuve</th></tr>`;
    $("settle-table").innerHTML = real.length ? head + real.map(settleRow).join("") : `<tr><td>${WAIT}</td></tr>`;
    $("settle-sim-table").innerHTML = sims.length ? head + sims.slice(0, 8).map(settleRow).join("") : `<tr><td>${WAIT}</td></tr>`;
    const s = real[0];
    if (!s) {
      $("settle-head").innerHTML = `<h2 class="label">Dernier règlement du tuyau 1→2</h2>${WAIT}`;
      return;
    }
    const x = S.SETTLE_FR[s.status] || { text: s.status, tone: "muted" };
    const lo = -(s.margin_pct || 0), hi = s.tolerance_pct;
    const pos = (v) => Math.max(0, Math.min(100, ((v - (lo - 10)) / (hi + 20 - lo)) * 100));
    $("settle-head").innerHTML = `<h2 class="label">Dernier règlement du tuyau 1→2 (pipe_12) · période ${S.period(s.period_start)}–${S.period(s.period_end)}</h2>
      <div class="kpis">
        ${kpi("Statut", x.text.split(" (")[0].toUpperCase(), x.text.includes("(") ? esc(x.text.split("(")[1].replace(")", "")) : "", "small tone-" + (x.tone === "start" ? "muted" : x.tone))}
        ${kpi("Envoyé (meter_out_1, site1)", S.energy(s.e_sent_kwh), `${esc(s.sent.n)} lectures signées`)}
        ${kpi("Reçu (meter_in_2, site2)", S.energy(s.e_received_kwh), `${esc(s.received.n)} lectures signées`)}
        ${kpi("Perte", S.pct(s.loss_pct, 1), `admise : ${S.num(lo, 0)} à ${S.pct(hi, 0)} (attendue ${S.pct(s.expected_loss_pct, 0)})`, s.status === "mismatch" ? "tone-warning" : "")}
      </div>
      <div class="socbar" style="margin-top:10px" title="bande de tolérance">
        <i style="left:${pos(lo)}%;width:${pos(hi) - pos(lo)}%;background:var(--grid)"></i>
        <i style="left:calc(${pos(s.loss_pct)}% - 3px);width:6px;background:${s.status === "mismatch" ? "var(--warning)" : "var(--ink)"}"></i>
        <b>perte ${esc(S.pct(s.loss_pct, 1))}</b></div>
      ${s.reason ? `<div class="${s.status === "mismatch" ? "tone-warning" : "muted"}" style="margin-top:6px">raison (passerelle) : ${esc(s.reason)}</div>` : ""}`;
  }

  // ------------------------------------------------------------------ d. alerts
  function alertLi(a, compact) {
    return `<li class="tone-${S.alertTone(a)}">${compact ? "" : `<time>${S.time(a.ts)}</time>`}<span class="src">${esc(S.alertSource(a))}${a.state === "cleared" ? " · levée" : ""}</span><span>${esc(S.alertText(a, contract))} <span class="muted mono">${esc(S.alertTech(a))}</span></span></li>`;
  }
  function renderAlerts() {
    const all = state.alerts || [];
    $("alert-list").innerHTML = all.length ? all.slice(0, 80).map((a) => alertLi(a)).join("") : `<li class="tone-muted"><span></span><span></span><span>aucune alerte</span></li>`;
    const act = state.active || [];
    $("alert-active").innerHTML = act.length ? act.map((a) => alertLi(a, true)).join("") : `<li class="tone-muted"><span></span><span>aucune alerte active</span></li>`;
    const ev = state.demo_events || [];
    const EV = { start: "démarrage de la pile", sim: "nœuds simulés lancés", tamper: "démo falsification", overclaim: "démo surdéclaration (site1)", netcut: "démo coupure réseau", divergence: "démo divergence du jumeau", drift: "démo dérive lente du jumeau", badconfig: "démo configuration invalide", step: "étape",
      jury_start: "jury : démarrage (cartes en REMOTE)", jury_act1: "jury : acte 1, fonctionnement normal", jury_tamper: "jury : falsification de la base",
      jury_netcut: "jury : coupure réseau du nœud 1", jury_leak: "jury : fuite détectée, mode SAFE", jury_overheat: "jury : surchauffe, mode SAFE",
      jury_reset: "jury : remise à zéro (reset, ballon à 54 °C)", jury_all: "jury : répétition complète" };
    $("demo-events").innerHTML = ev.length
      ? ev.map((e) => `<li><time>${S.time(e.ts)}</time><span>${esc(EV[e.kind] || e.kind)}${e.phase ? " : " + esc(e.phase) : ""}${e.detail ? ` <span class="muted">${esc(e.detail)}</span>` : ""}</span></li>`).join("")
      : `<li><span></span><span class="muted">aucune étape de démo lancée</span></li>`;
  }

  // ------------------------------------------------------------------ e. AI
  const ACT = ["heater_1", "pump_1", "chiller_1", "pump_2"];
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
      rows += `<div class="duty-row"><span>${S.ACT_FR[m]}</span>
        <div class="duty-bar" title="barre : demandé · trait : mesuré">${rq ? `<i style="width:${rq.value * 100}%"></i>` : ""}${S.isNum(meas) ? `<u style="left:calc(${meas * 100}% - 1px)"></u>` : ""}</div>
        <span>${rq ? esc(S.fmt(rq.value, "ratio")) : "—"}</span><span class="${st === "refusée" ? "tone-warning" : st === "acceptée" ? "tone-ok" : "muted"}" style="font-size:14px">${esc(st || "")}</span></div>
        <div class="muted" style="font-size:14px;margin:-4px 0 6px 7em">appliqué ${sp ? esc(S.fmt(sp.value, "ratio")) : "—"} · mesuré ${S.isNum(meas) ? esc(S.fmt(meas, "ratio")) : "—"}</div>`;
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
        ${log ? kpi("Temps de résolution", S.num(log.solve_s, 2) + NB + "s", "dernier plan MPC") : ""}
      </div>
      <h2 class="label gap-top">Mode de chaque carte (STM32)</h2>${modes}`;
    const lines = (pl.log || []).slice().reverse().slice(0, 6);
    $("ia-log").innerHTML = `<h2 class="label">Journal du MPC (planner.log)</h2>` + (lines.length
      ? `<ul class="list">${lines.map((x) => {
          const rules = Object.entries(x.rules || {}).filter(([, v]) => v).map(([k]) => k);
          const slack = Object.entries(x.slack || {}).filter(([, v]) => v > 0).map(([k, v]) => `${k} ${S.num(v, 2)}`);
          return `<li><time>${S.time(x.ts)}</time><span>${Object.entries(x.duties || {}).map(([m, v]) => `${S.ACT_FR[m] || esc(m)} ${S.num(v * 100, 0)}${NB}%`).join(" · ")}
            <div class="muted" style="font-size:14px">résolu en ${S.num(x.solve_s, 2)}${NB}s${rules.length ? " · règles : " + esc(rules.join(", ")) : ""}${slack.length ? " · marges : " + esc(slack.join(", ")) : ""}</div></span></li>`;
        }).join("")}</ul>`
      : `<span class="muted">${pl.kind === "edge_ai" ? S.WAIT : "pas de journal MPC (planificateur : " + esc(kind) + ")"}</span>`);
    renderSim24();
  }

  /** edge_ai 24 h run (edge_ai/results/2026-11-16_v4/summary.json): a SIMULATION, never mixed
   * with the measured values; labelled as such. Nothing shown if the file is missing. */
  function renderSim24() {
    const s = state.sim24;
    if (!s) {
      $("ia-modes").innerHTML = `<h2 class="label">Simulation 24 h</h2><span class="muted">résultat de simulation absent (edge_ai/results/2026-11-16_v4/summary.json)</span>`;
      return;
    }
    const kwh = (wh) => S.num(wh / 1000, 2) + NB + "kWh";
    $("ia-modes").innerHTML = `<h2 class="label">Simulation 24 h : MPC vs planning fixe ${badge("SIMULATION, PAS UNE MESURE", "sim", true)}</h2>
      <div class="kpis">
        ${kpi("Électricité (MPC)", (s.saving_pct > 0 ? "−" : "+") + S.num(Math.abs(s.saving_pct), 0) + NB + "%", `${kwh(s.energy_wh.mpc)} au lieu de ${kwh(s.energy_wh.fixed)} (planning fixe)`, "tone-ok")}
        ${kpi("Coût (tarif fictif)", (s.cost_saving_pct > 0 ? "−" : "+") + S.num(Math.abs(s.cost_saving_pct), 0) + NB + "%", esc(s.tariff || ""), "small")}
        ${kpi("Confort (dans la bande)", S.num((s.in_band_pct || {}).mpc, 0) + NB + "%", "chaud et froid, " + S.num(s.hours, 0) + NB + "h", "small")}
        ${kpi("Ballon chaud max (MPC)", S.num((s.T_top_max || {}).mpc, 1) + NB + "°C", "borne dure " + esc(contract.control.T_max_mpc) + NB + "°C", "small")}
      </div>
      <p class="muted" style="font-size:14px;margin-top:8px">Simulation (${esc(s.track || "PlantSim")}, ${esc(s.t0_utc || "")}) sur le banc de conception v4 : ces chiffres ne viennent PAS des cartes et n'entrent dans aucun total, preuve ou règlement. <span class="mono">${esc(s.command || "")}</span></p>`;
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
      <span class="muted">écart = jumeau − mesuré ; alerte au-delà du seuil : ${Object.entries(thr).map(([u, x]) => `${S.num(x, 1)}${NB}${esc(S.UNIT[u] !== undefined ? S.UNIT[u] || "" : u)}`).join(" · ")}${cus ? " · CUSUM sur |écart| (seuils dans le contrat)" : ""}</span>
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
      el.querySelector(".hd").innerHTML = `<span><b>${esc(real)}.${esc(v)}</b> <span class="muted">${esc(S.quantityLabel(contract, real, v))}</span></span>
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
    $("aas-detail").innerHTML = `<h2 class="label">${esc(inst.name)} · instance de ${esc(typ.name)} <span class="mono" style="font-size:14px">${esc(inst.id)}</span></h2>
      <div class="tile-row" style="margin-bottom:8px">site <b>${esc(np.SiteId)}</b> · carte ${esc(np.Device)} ${np.Simulated === "true" ? badge("SIMULÉ", "sim", true) : badge("RÉEL", "muted")} ${np.TwinOf ? `jumeau de <b>${esc(np.TwinOf)}</b>` : ""} ${np.Variant ? "· variante " + esc(np.Variant) : ""}</div>
      <table class="tbl"><tr><th>Paramètre</th><th>Valeur</th><th>Unité</th><th>Origine</th></tr>
      ${inst.parameters.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.value)}</td><td>${esc(p.unit || "")}</td><td>${origin(p)}${p.note ? `<div class="muted" style="font-size:14px">${esc(p.note)}</div>` : ""}</td></tr>`).join("") || `<tr><td class="muted">aucun paramètre</td></tr>`}</table>
      <h2 class="label gap-top">Variables du type ${esc(typ.name)}</h2>
      <table class="tbl"><tr><th>Variable</th><th>Unité</th><th>Nature</th><th>Agrégation</th><th>Formule / remarque</th></tr>
      ${typ.variables.map((v) => `<tr><td>${esc(v.name)}</td><td>${esc(v.unit || "")}</td><td>${esc({ measured: "mesurée", estimated: "estimée", status: "état" }[v.kind] || v.kind || "")}${v.optional === "True" ? " (optionnelle)" : ""}</td><td>${esc(v.agg || "")}</td><td>${esc(v.formula || "")}</td></tr>`).join("")}</table>`;
  }

  // ------------------------------------------------------------------ h. site detail (the dense site cards live here)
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
  function proofList(site) {
    const b = (state.batches || []).find((x) => x.site === site && x.state);
    if (!b) return `<li><b>${site}</b> ${WAIT}</li>`;
    const x = S.STATE_FR[b.state] || { text: b.state, tone: "muted" };
    const vr = (state.verify || {})[b.batch];
    return `<li class="pl"><b>${site}</b><span>${S.period(b.period_start)} · ${esc(b.n)} enreg.</span>${badge(x.text, x.tone)}<span>${hashscan(b.hedera, vr)}</span></li>`;
  }
  function siteCard(site) {
    const o = S.siteOnline(state, contract, site);
    const off = o.known && o.on === 0;
    const md = ((state.sites[site] || {}).mode || {}).mode;
    const head = (name) => `<div class="tile-head"><h2>${site}</h2><span class="name">${name}</span>${badge("RÉEL", "muted")}</div>
      <div class="tile-row">${onlineLine(site)} ${modeBadge(site)}</div>`;
    if (site === "site1") {
      const t = L("tank_hot_1");
      const layers = ["T_top", "T_upper", "T_lower", "T_bot"].map((v) => {
        const x = t ? t[v] : null;
        return `<div style="background:${tempColor(x)}">${S.isNum(x) ? S.num(x, 1) : "—"}<span>${S.varLabel(v)}</span></div>`;
      }).join("");
      const cut = L("heater_1") ? L("heater_1").cutoff_tripped : undefined;
      const leak = t ? t.leak : undefined;                  // optional drip-tray sensor (prototype)
      const ph = L("heater_1") ? L("heater_1").P_heater : null;
      const virt = S.isNum(ph) && ph < 1 && S.isNum((L("heater_1") || {}).duty) && L("heater_1").duty > 0;
      return `<div class="panel synth ${off ? "off" : ""} mode-${md}">${head("source de chaleur")}
        <div class="strat"><div class="layers" title="tank_hot_1 : 4 couches (°C)">${layers}</div>
          <div class="kpis" style="flex:1">
            ${kpi("Chauffage (heater_1)", val("heater_1", "P_heater"), "consigne " + (val("heater_1", "duty") || "—") + (virt ? " · LED seulement (prototype sans résistance)" : ""))}
            ${leak === undefined ? "" : kpi("Capteur de fuite", leak ? "FUITE" : "sec", "bac sous le thermos", leak ? "tone-warning" : "small")}
            ${kpi("Thermostat KSD301", cut === undefined ? null : cut ? "OUVERT" : "fermé", "coupe seul à 60" + NB + "°C", cut ? "tone-warning" : "small")}
            ${kpi("Pompe 1 débit", val("pump_1", "flow_rate", 2), "de meter_out_1 · consigne " + (val("pump_1", "duty") || "—"))}
            ${kpi("Ambiante (ambient_1)", val("ambient_1", "T_amb"), null, "small")}
          </div></div>
        ${socBar("tank_hot_1", "hot")}<span class="soc-cap">SOC indicatif : moyenne des 4 couches entre ${esc(info("tank_hot_1").params.T_in_min)}${NB}°C (0${NB}%) et ${esc(contract.control.T_max_mpc)}${NB}°C (100${NB}%)</span>
        <h3 class="label gap-top">Preuve (dernière période)</h3><ul class="list proofs">${proofList(site)}</ul></div>`;
    }
    return `<div class="panel synth ${off ? "off" : ""} mode-${md}">${head("production de froid")}
      <div class="kpis">
        ${kpi("Eau froide (tank_cold_1)", val("tank_cold_1", "T_cold"))}
        ${kpi("Entrée chiller (T_drive)", val("chiller_1", "T_drive") || val("meter_in_2", "T_supply"), "sonde d'entrée du tuyau (meter_in_2)")}
        ${kpi("Q_cold", val("chiller_1", "Q_cold"), "chiller à absorption émulé (loi COP), estimé")}
        ${kpi("Module Peltier", val("chiller_1", "P_peltier"), "électrique, estimé · consigne " + (val("chiller_1", "duty") || "—"))}
        ${kpi("Pompe 2", val("pump_2", "duty"), "débit : n/a (pas de débitmètre)", "small")}
        ${kpi("Ambiante (ambient_2)", val("ambient_2", "T_amb"), null, "small")}
      </div>
      ${socBar("tank_cold_1", "cold")}<span class="soc-cap">SOC indicatif : T_cold entre ${esc(info("tank_cold_1").params.T_in_max)}${NB}°C (0${NB}%) et ${esc(info("tank_cold_1").params.T_min)}${NB}°C (100${NB}%)</span>
      <h3 class="label gap-top">Preuve (dernière période)</h3><ul class="list proofs">${proofList(site)}</ul></div>`;
  }
  function pipeCard() {
    const mo = L("meter_out_1"), mi = L("meter_in_2");
    const q1 = S.pipeHeat(info("meter_out_1"), mo), q2 = S.pipeHeat(info("meter_in_2"), mi);
    const below = (M("meter_out_1").latest || {}).below_range || [];
    const last = realSettlements()[0];
    const st = last ? S.SETTLE_FR[last.status] || { text: last.status, tone: "muted" } : null;
    return `<div class="panel synth"><div class="tile-head"><h2>pipe_12</h2><span class="name">site1 → site2, eau chaude, tuyau réel</span></div>
      <div class="kpis">${kpi("Débit (meter_out_1)", mo && S.isNum(mo.flow) ? S.fmt(mo.flow, "L/min", 2) : null, below.length ? '<span class="tone-caution">sous la plage du débitmètre (1,0' + NB + "L/min)</span>" : "débit signé par meter_out_1")}
        ${kpi("Chaleur envoyée", q1 === null ? null : S.power(q1), `aller ${val("meter_out_1", "T_supply") || "—"} · retour ${val("meter_out_1", "T_return") || "—"}`)}
        ${kpi("Chaleur reçue", q2 === null ? null : S.power(q2), `meter_in_2 : aller ${val("meter_in_2", "T_supply") || "—"} · retour ${val("meter_in_2", "T_return") || "—"}`)}</div>
      <span class="soc-cap">ṁ·c_p·(T_aller − T_retour) des valeurs signées</span>
      <div class="pipe-box ${last && last.status === "mismatch" ? "st-warning" : ""}">
        ${last ? `<span>Règlement ${S.period(last.period_start)} : ${badge(st.text.split(" (")[0], st.tone === "start" ? "muted" : st.tone, st.tone === "warning" || st.tone === "ok")}</span>
        <span>envoyé ${esc(S.energy(last.e_sent_kwh))} · reçu ${esc(S.energy(last.e_received_kwh))}</span>
        <span>perte ${esc(S.pct(last.loss_pct, 1))} (tolérance ${esc(S.pct(last.tolerance_pct, 0))})</span>` : `<span>Règlement : ${WAIT}</span>`}
      </div></div>`;
  }
  function twinCard() {
    const tw = L("twin_tank_hot_1");
    const sims = (state.settlements || []).filter((s) => s.type === "settlement_sim" && s.status);
    const ls = sims[0];
    const worst = Object.entries(state.gaps || {}).flatMap(([t2, vs]) => Object.entries(vs).map(([v, g]) => ({ tw: t2, v, g })))
      .sort((a, b) => Math.abs(b.g.diff) / b.g.threshold - Math.abs(a.g.diff) / a.g.threshold)[0];
    const act = (state.active || []).filter((a) => a.type === "twin_divergence" || a.type === "twin_drift");
    return `<div class="panel synth twin"><div class="tile-head"><h2>site3</h2><span class="name">jumeau numérique de site1 + site2</span>${badge("SIMULÉ", "sim", true)}
        ${onlineLine("site3")} ${act.length ? badge(act.length + " divergence(s)", "caution", true) : ""}</div>
      <div class="kpis">
        ${kpi("Ballon chaud (haut)", tw ? S.fmt(tw.T_top, "degC") : null, "prédiction (twin_tank_hot_1)")}
        ${kpi("Ballon chaud (bas)", tw ? S.fmt(tw.T_bot, "degC") : null, "prédiction")}
        ${kpi("Eau froide", val("twin_tank_cold_1", "T_cold"), "prédiction")}
        ${kpi("Q_cold", val("twin_chiller_1", "Q_cold"), "émulé (loi COP), prédiction")}
        ${kpi("Plus grand écart", worst ? S.fmt(Math.abs(worst.g.diff), worst.g.unit, 2) : null, worst ? `${esc(worst.g.real)}.${esc(worst.v)}, seuil ${esc(S.fmt(worst.g.threshold, worst.g.unit, 1))}` : "")}
      </div></div>`;
  }
  function pipe13Card() {
    const sims = (state.settlements || []).filter((s) => s.type === "settlement_sim" && s.status);
    const ls = sims[0];
    return `<div class="panel synth"><div class="tile-head"><h2>pipe_13</h2><span class="name">tuyau virtuel site1 → site3</span>${badge("SIMULÉ", "sim")}</div>
      ${ls ? `<div class="kpis">${kpi("Règlement " + S.period(ls.period_start), (S.SETTLE_FR[ls.status] || { short: ls.status }).short, "settlement_sim : jamais dans les totaux réels", "small")}
        ${kpi("Envoyé / reçu", `${S.energy(ls.e_sent_kwh)} / ${S.energy(ls.e_received_kwh)}`, "perte " + esc(S.pct(ls.loss_pct, 1)), "small")}</div>` : WAIT}
      <h3 class="label gap-top">Preuve (dernière période)</h3><ul class="list proofs">${proofList("site3")}</ul></div>`;
  }
  function renderSite() {
    $("site-tabs").innerHTML = ["site1", "site2", "site3"]
      .map((s) => `<button data-s="${s}" class="${s === siteSel ? "on" : ""}">${s}${s === "site3" ? " · SIMULÉ" : ""}</button>`)
      .join("") + `<span class="tile-row" style="margin-left:16px">${onlineLine(siteSel)} ${siteSel !== "site3" ? modeBadge(siteSel) : ""}</span>`;
    $("site-synth").innerHTML = siteSel === "site3" ? twinCard() + pipe13Card() : siteCard(siteSel) + pipeCard();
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
      el.querySelector(".hd").innerHTML = `<b>${esc(m)}</b><span class="muted">${esc(S.machineLabel(contract, m))} · ${esc(i.type)}${i.variant ? " · " + esc(i.variant) : ""}</span>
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
    return [css("--ink"), css("--heat"), css("--cold"), css("--ok"), css("--caution"), css("--sim")][k % 6];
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
  const hhmm = (t, sec) => new Date(t * 1000).toLocaleTimeString("fr-FR", { hour12: false, hour: "2-digit", minute: "2-digit", second: sec ? "2-digit" : undefined });
  /** Hover tooltip with the exact values (synced across the overview charts). */
  function tipPlugin(holder) {
    let tip;
    return {
      hooks: {
        init: (u) => {
          tip = document.createElement("div");
          tip.className = "u-tip";
          tip.hidden = true;
          u.over.appendChild(tip);
          u.over.addEventListener("mouseleave", () => (tip.hidden = true));
        },
        setCursor: (u) => {
          const i = u.cursor.idx;
          if (i === null || i === undefined || u.cursor.left < 0) {
            tip.hidden = true;
            return;
          }
          const sp = holder.spec;
          const rows = [`<b>${hhmm(u.data[0][i], true)}</b>`];
          sp.series.forEach((s, k) => {
            if (s.tip === false) return;
            const v = u.data[k + 1][i];
            if (v === null || v === undefined) return;
            rows.push(`<i style="background:${s.stroke}"></i>${esc(s.label)} : ${esc((s.fmt || sp.fmt || ((x) => S.num(x, 1)))(v))}`);
          });
          tip.innerHTML = rows.join("<br>");
          tip.hidden = false;
          const w = tip.offsetWidth, x = u.cursor.left;
          tip.style.left = (x + 14 + w > u.over.clientWidth ? Math.max(0, x - w - 14) : x + 14) + "px";
          tip.style.top = "2px";
        },
      },
    };
  }
  /** spec: {series: [{label, stroke, width, dash, points, scale, fmt, tip}], data: [x, ...ys], y: [lo, hi] | null,
      c: [lo, hi] (right scale), x: [from, to], bands, shade: {on: [0|1], color}, tip, sync, yFmt, noX, xTime} */
  function draw(id, el, spec) {
    if (!el) return;
    const sig = spec.series.map((s) => s.label + s.stroke + (s.scale || "")).join("|") + (spec.tip ? "t" : "") + (spec.c ? "c" : "");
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
      const holder = { spec };
      const fmtT = (u, splits) => splits.map((t) => hhmm(t, spec.xTime !== "min"));
      const scales = { x: { time: true, range: spec.x ? () => holder.spec.x : undefined }, y: spec.y ? { range: () => holder.spec.y } : { auto: true } };
      if (spec.c) scales.c = { range: () => holder.spec.c };
      const axes = [
        Object.assign(axis(), { values: spec.x ? (u, sp) => sp.map((t) => hhmm(t, false)) : fmtT, space: 70, size: 30, grid: { show: false } }, spec.noX ? { show: false, size: 0 } : {}),
        Object.assign({ size: spec.yFmt ? 62 : 44 }, axis(), { values: (u, sp) => sp.map(spec.yFmt || ((v) => S.num(v, Math.abs(v) < 10 && v % 1 ? 1 : 0))) }),
      ];
      if (spec.c) axes.push(Object.assign(axis(), { scale: "c", side: 1, size: 36, grid: { show: false }, values: (u, sp) => sp.map((v) => S.num(v, 0)) }));
      const hooks = {
        drawAxes: [
          (u) => {
            const sh = holder.spec.shade;
            if (!sh) return;
            const ctx = u.ctx, xs = u.data[0];
            ctx.save();
            ctx.fillStyle = sh.color;
            let i = 0;
            while (i < xs.length) {
              if (sh.on[i]) {
                let j = i;
                while (j + 1 < xs.length && sh.on[j + 1]) j++;
                const x0 = u.valToPos(xs[i], "x", true), x1 = u.valToPos(xs[j], "x", true);
                ctx.fillRect(x0, u.bbox.top, Math.max(2, x1 - x0), u.bbox.height);
                i = j + 1;
              } else i++;
            }
            ctx.restore();
          },
        ],
      };
      const u = new uPlot(
        {
          ...size(el),
          legend: { show: false },
          cursor: spec.tip ? { sync: spec.sync ? { key: spec.sync } : undefined, points: { size: 7 }, drag: { x: false, y: false } } : { show: false },
          scales,
          axes,
          series: [{}, ...spec.series.map((s) => Object.assign({ width: 2, points: { show: false }, spanGaps: spec.spanGaps !== false }, s))],
          bands: spec.bands || [],
          hooks,
          plugins: spec.tip ? [tipPlugin(holder)] : [],
        },
        spec.data,
        el,
      );
      c = charts[id] = { u, el, sig, holder };
      new ResizeObserver(() => {
        if (el.clientWidth > 0 && charts[id] === c) u.setSize(size(el));
      }).observe(el);
    } else {
      c.holder.spec = spec;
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
  const fT = (v) => S.fmt(v, "degC", 1);
  const fW = (v) => S.power(v);

  // the 4 overview charts: same 10-minute window, cursors synced
  function overviewCharts(from, to) {
    const X = [from, to];
    const tmax = contract.control.T_max_mpc || 55;
    const h = windowed(rings.tank_hot_1, from), tw = windowed(rings.twin_tank_hot_1, from);
    const twTop = S.nearest(tw, h.t, (r) => (r && S.isNum(r.T_top) ? r.T_top : null), 6);
    const hv = (v) => S.column(h, v);
    const allT = [...hv("T_top"), ...hv("T_bot"), ...twTop].filter(S.isNum);
    draw("ov-hot", $("ch-hot"), {
      series: [
        { label: "haut", stroke: css("--heat-1"), width: 2.5 },
        { label: "milieu haut", stroke: css("--heat-2"), width: 1.5 },
        { label: "milieu bas", stroke: css("--heat-3"), width: 1.5 },
        { label: "bas", stroke: css("--heat-4"), width: 1.5 },
        { label: `limite ${tmax}${NB}°C`, stroke: css("--warning"), width: 1.5, dash: [7, 5] },
        { label: "jumeau (haut)", stroke: css("--sim"), width: 2, dash: [5, 4] },
      ],
      data: [h.t, hv("T_top"), hv("T_upper"), hv("T_lower"), hv("T_bot"), constLine(h.t, tmax), twTop],
      y: [Math.floor(Math.min(30, ...allT) / 5) * 5, Math.max(tmax + 5, Math.ceil(Math.max(...allT, 0) + 2))],
      x: X, tip: true, sync: "ov", fmt: fT,
    });
    const v1 = L("tank_hot_1");
    const st1 = staleAgo("site1");
    $("cap-hot").innerHTML = v1 && S.isNum(v1.T_top) ? `haut <b class="${st1 !== null ? "tone-muted" : ""}">${esc(S.fmt(v1.T_top, "degC"))}</b>${st1 !== null ? " · " + esc(st1) : ""}` : WAIT;
    setTip($("cap-hot"), "tank_hot_1.T_top (twin_tank_hot_1.T_top en pointillés)");
    $("lg-hot").innerHTML = `<span><i style="background:${css("--heat-1")}"></i>haut</span><span><i style="background:${css("--heat-2")}"></i>milieu haut</span><span><i style="background:${css("--heat-3")}"></i>milieu bas</span><span><i style="background:${css("--heat-4")}"></i>bas</span><span><i class="dash" style="background:${css("--warning")}"></i>limite ${tmax}${NB}°C</span><span><i class="dash" style="background:${css("--sim")}"></i>jumeau</span>`;

    // cold: water + driving temperature, 45 °C threshold, Peltier band
    const c = windowed(rings.tank_cold_1, from), d = windowed(rings.meter_in_2, from), ch = windowed(rings.chiller_1, from);
    const drive = S.nearest(d, c.t, (r) => (r && S.isNum(r.T_supply) ? r.T_supply : null), 6);
    const on = S.nearest(ch, c.t, (r) => (r && S.isNum(r.duty) && r.duty > 0.01 ? 1 : 0), 10);
    const tdr = info("chiller_1").params ? info("chiller_1").params.T_drive_min : null;
    const allC = [...S.column(c, "T_cold"), ...drive].filter(S.isNum);
    draw("ov-cold", $("ch-cold"), {
      series: [
        { label: "eau froide", stroke: css("--cold"), width: 2.5 },
        { label: "T motrice (entrée chiller)", stroke: css("--heat"), width: 1.5 },
        { label: `seuil ${tdr}${NB}°C`, stroke: css("--caution"), width: 1.5, dash: [7, 5] },
      ],
      data: [c.t, S.column(c, "T_cold"), drive, constLine(c.t, S.isNum(tdr) ? tdr : null)],
      y: [0, Math.max(55, Math.ceil(Math.max(...allC, 0) + 3))],
      shade: { on, color: alpha(css("--cold-2"), 0.16) },
      x: X, tip: true, sync: "ov", fmt: fT,
    });
    const tc = L("tank_cold_1");
    const st2 = staleAgo("site2");
    $("cap-cold").innerHTML = tc && S.isNum(tc.T_cold) ? `eau froide <b class="${st2 !== null ? "tone-muted" : ""}">${esc(S.fmt(tc.T_cold, "degC"))}</b>${st2 !== null ? " · " + esc(st2) : ""}` : WAIT;
    setTip($("cap-cold"), "tank_cold_1.T_cold ; T motrice = meter_in_2.T_supply ; bande bleue = Peltier en marche (chiller_1.duty > 0)");
    $("lg-cold").innerHTML = `<span><i style="background:${css("--cold")}"></i>eau froide</span><span><i style="background:${css("--heat")}"></i>T motrice</span><span><i class="dash" style="background:${css("--caution")}"></i>seuil ${S.isNum(tdr) ? tdr + NB + "°C" : "—"}</span><span><i class="blk" style="background:${alpha(css("--cold-2"), 0.35)}"></i>Peltier en marche</span>`;

    // pipe power: sent vs received, gap shaded
    const o = windowed(rings.meter_out_1, from), r = windowed(rings.meter_in_2, from);
    const sent = o.rows.map((x) => S.pipeHeat(info("meter_out_1"), x));
    const recv = S.nearest(r, o.t, (x) => S.pipeHeat(info("meter_in_2"), x), 6);
    const allP = [...sent, ...recv].filter(S.isNum);
    draw("ov-pipe", $("ch-pipe"), {
      series: [
        { label: "envoyé", stroke: css("--heat"), width: 2.5, spanGaps: false },
        { label: "reçu", stroke: css("--cold"), width: 2, spanGaps: false },
      ],
      data: [o.t, sent, recv],
      bands: [{ series: [1, 2], fill: alpha(css("--heat"), 0.18) }],
      y: [Math.min(0, ...allP), Math.max(50, Math.ceil((Math.max(...allP, 0) * 1.15) / 10) * 10)],
      x: X, tip: true, sync: "ov", fmt: fW, spanGaps: false,
    });
    const q1 = S.pipeHeat(info("meter_out_1"), L("meter_out_1")), q2 = S.pipeHeat(info("meter_in_2"), L("meter_in_2"));
    $("cap-pipe").innerHTML = q1 === null ? WAIT : `<b>${esc(S.power(q1))}</b> → <b class="${st2 !== null ? "tone-muted" : ""}">${q2 === null ? "?" : esc(S.power(q2))}</b>${st2 !== null ? " · " + esc(st2) : ""}`;
    setTip($("cap-pipe"), "pipe_12 : meter_out_1 (envoyé) → meter_in_2 (reçu), ṁ·c_p·ΔT des valeurs signées");
    $("lg-pipe").innerHTML = `<span><i style="background:${css("--heat")}"></i>envoyé (site1)</span><span><i style="background:${css("--cold")}"></i>reçu (site2)</span><span><i class="blk" style="background:${alpha(css("--heat"), 0.35)}"></i>écart</span>`;
    const ps = realSettlements().filter((s) => s.period_start >= from - 60).slice(0, 10).reverse();
    $("periods").innerHTML = ps.length
      ? ps.map((s) => `<span class="p s-${esc(s.status)}" data-tip="${esc(`Règlement ${S.period(s.period_start)}–${S.period(s.period_end)} : ${(S.SETTLE_FR[s.status] || { text: s.status }).text}\nenvoyé ${S.energy(s.e_sent_kwh)} · reçu ${S.energy(s.e_received_kwh)} · perte ${S.pct(s.loss_pct, 1)} (tolérance ${S.pct(s.tolerance_pct, 0)})\n${s.id}`)}">${S.period(s.period_start)}</span>`).join("") +
        `<span class="muted">règlements : <b class="tone-ok">conforme</b> · <b class="tone-warning">écart</b> · non mesuré · démarrage</span>`
      : `<span class="wait">règlements : ${S.WAIT}</span>`;

    // twin vs real: largest gap in °C, divergence threshold, CUSUM
    const site3 = contract.sites.find((s) => s.id === "site3") || {};
    const thr = (site3.divergence_thresholds || {}).degC;
    const cus = (site3.drift_cusum || {}).degC;
    const keys = Object.keys(rings).filter((k) => k.startsWith("gap:"));
    const degVars = {};
    for (const k of keys) {
      const t = k.slice(4);
      degVars[k] = Object.entries((contract.machines[t] || {}).variables || {}).filter(([, s]) => s.unit === "degC").map(([v]) => v);
    }
    const base = windowed(rings["gap:twin_tank_hot_1"], from);
    const others = keys.filter((k) => k !== "gap:twin_tank_hot_1").map((k) => [k, windowed(rings[k], from)]);
    const maxOf = (row, k, pre) => {
      let m = null;
      for (const v of degVars[k] || []) {
        const x = row && row[pre + v];
        if (S.isNum(x)) m = m === null ? Math.abs(x) : Math.max(m, Math.abs(x));
      }
      return m;
    };
    const gapMax = base.rows.map((row) => maxOf(row, "gap:twin_tank_hot_1", ""));
    const cusMax = base.rows.map((row) => maxOf(row, "gap:twin_tank_hot_1", "cusum:"));
    for (const [k, rg] of others) {
      const g2 = S.nearest(rg, base.t, (row) => maxOf(row, k, ""), 6);
      const c2 = S.nearest(rg, base.t, (row) => maxOf(row, k, "cusum:"), 6);
      g2.forEach((x, i) => { if (S.isNum(x)) gapMax[i] = gapMax[i] === null ? x : Math.max(gapMax[i], x); });
      c2.forEach((x, i) => { if (S.isNum(x)) cusMax[i] = cusMax[i] === null ? x : Math.max(cusMax[i], x); });
    }
    const series = [
      { label: "plus grand écart", stroke: css("--sim"), width: 2.5 },
      { label: `seuil de divergence ${S.num(thr, 0)}${NB}°C`, stroke: css("--warning"), width: 1.5, dash: [7, 5] },
    ];
    const data = [base.t, gapMax, constLine(base.t, S.isNum(thr) ? thr : null)];
    if (cus) {
      series.push({ label: "CUSUM", stroke: css("--caution"), width: 1.5, scale: "c", fmt: (v) => S.num(v, 1) });
      series.push({ label: `seuil CUSUM ${S.num(cus.threshold, 0)}`, stroke: css("--caution"), width: 1, dash: [3, 4], scale: "c", fmt: (v) => S.num(v, 0) });
      data.push(cusMax, constLine(base.t, cus.threshold));
    }
    const gm = Math.max(0, ...gapMax.filter(S.isNum));
    draw("ov-twin", $("ch-twin"), {
      series, data,
      y: [0, Math.max((thr || 2) * 1.6, Math.ceil(gm + 0.5))],
      c: cus ? [0, cus.threshold * 1.6] : null,
      x: X, tip: true, sync: "ov", fmt: (v) => S.fmt(v, "degC", 2),
    });
    const worst = worstTwinGap();
    $("cap-twin").innerHTML = worst ? `écart max <b>${esc(S.fmt(Math.abs(worst.g.diff), "degC", 2))}</b>` : WAIT;
    setTip($("cap-twin"), worst ? `${worst.tw} vs ${worst.g.real}.${worst.v} : jumeau ${S.fmt(worst.g.simulated, "degC", 2)}, mesuré ${S.fmt(worst.g.measured, "degC", 2)}${cus ? `\nCUSUM : marge ${S.num(cus.margin, 1)}${NB}°C, seuil ${S.num(cus.threshold, 0)} (alerte twin_drift)` : ""}` : "");
    $("lg-twin").innerHTML = `<span><i style="background:${css("--sim")}"></i>plus grand écart (°C)</span><span><i class="dash" style="background:${css("--warning")}"></i>seuil ${S.isNum(thr) ? S.num(thr, 0) + NB + "°C" : "—"}</span>${cus ? `<span><i style="background:${css("--caution")}"></i>CUSUM (axe droit), seuil ${S.num(cus.threshold, 0)}</span>` : ""}`;
  }

  function updateCharts() {
    if (!contract || !state) return;
    const to = lastT();
    const from = to - WINDOW_S;
    if (screen === "vue") overviewCharts(from, to);
    if (screen === "ia") {
      const r = windowed(rings.tank_hot_1, from);
      const ymax = contract.control.T_max_mpc || 55;
      draw("ttop", $("plot-ttop"), {
        series: [
          { label: "haut", stroke: css("--heat-1"), width: 3 },
          { label: "milieu haut", stroke: css("--heat-2"), width: 1.5 },
          { label: "milieu bas", stroke: css("--heat-3"), width: 1.5 },
          { label: "bas", stroke: css("--heat-4"), width: 1.5 },
          { label: "55", stroke: css("--warning"), width: 2, dash: [8, 6] },
        ],
        data: [r.t, S.column(r, "T_top"), S.column(r, "T_upper"), S.column(r, "T_lower"), S.column(r, "T_bot"), constLine(r.t, ymax)],
        y: [20, ymax + 7],
        tip: true, fmt: fT,
      });
      const rs = ACT.map((m) => windowed(rings[m], from));
      const ts = [...new Set(rs.flatMap((x) => x.t))].sort((a, b) => a - b);
      const cols = rs.map((x) => {
        const map = new Map(x.t.map((t, k) => [t, x.rows[k]]));
        return ts.map((t) => (map.has(t) && S.isNum(map.get(t).duty) ? map.get(t).duty * 100 : null));
      });
      const cl = [css("--heat"), css("--heat-3"), css("--cold"), css("--ai")];
      draw("duty", $("plot-duty"), {
        series: ACT.map((m, k) => ({ label: S.ACT_FR[m], stroke: cl[k], width: 2 })),
        data: [ts, ...cols],
        y: [0, 100],
        tip: true, fmt: (v) => S.num(v, 0) + NB + "%",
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
        const u = unitOf(t, v);
        draw(`tw-${t}-${v}`, $(`tp-${t}-${v}`), {
          series: [
            { label: "réel", stroke: css("--ink"), width: 2 },
            { label: "jumeau", stroke: css("--sim"), width: 2, dash: [6, 4] },
          ],
          data: [ts, col(rr), col(rt)],
          tip: true, fmt: (x) => S.fmt(x, u, 2),
        });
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
      const wh = (x) => x * 1000;
      const ts = ss.map((s) => s.period_start);
      const sent = ss.map((s) => wh(s.e_sent_kwh));
      const lo = ss.map((s) => wh(s.e_sent_kwh * (1 - s.tolerance_pct / 100)));
      const hi = ss.map((s) => wh(s.e_sent_kwh * (1 + (s.margin_pct || 0) / 100)));
      const rec = ss.map((s) => (s.status === "mismatch" ? null : wh(s.e_received_kwh)));
      const bad = ss.map((s) => (s.status === "mismatch" ? wh(s.e_received_kwh) : null));
      for (let k = ss.length - 1; k > 0; k--) {
        const per = (ss[k].period_end - ss[k].period_start) || 60;
        if (ts[k] - ts[k - 1] > 2 * per) {
          for (const arr of [ts, hi, lo, sent, rec, bad]) arr.splice(k, 0, arr === ts ? ts[k - 1] + per : null);
        }
      }
      draw("settle", $("plot-settle"), {
        series: [
          { label: "haut", stroke: "transparent", width: 0, tip: false },
          { label: "bas", stroke: "transparent", width: 0, tip: false },
          { label: "envoyé", stroke: css("--heat"), width: 2.5, points: { show: true, size: 7 } },
          { label: "reçu", stroke: css("--cold"), width: 0, points: { show: true, size: 11, fill: css("--cold") } },
          { label: "écart", stroke: css("--warning"), width: 0, points: { show: true, size: 14, fill: css("--warning") } },
        ],
        data: [ts, hi, lo, sent, rec, bad],
        bands: [{ series: [1, 2], fill: alpha(css("--grid"), 0.8) }],
        xTime: "min",
        yFmt: (v) => S.num(v, 1),
        spanGaps: false,
        tip: true, fmt: (v) => S.num(v, 1) + NB + "Wh",
      });
    }
    if (screen === "site") {
      for (const m of siteMachines(siteSel)) {
        const pv = plotVars(m);
        let r = windowed(rings[m], from);
        if (info(m).shared && pv.vars.some((v) => info(m).shared[v])) {
          const src = info(m).shared[pv.vars.find((v) => info(m).shared[v])].split(".");
          const rs = windowed(rings[src[0]], from);
          r = { t: rs.t, rows: rs.rows.map((x) => ({ [pv.vars[0]]: x[src[1]] })) };
        }
        const scale = pv.unit === "ratio" ? 100 : 1;
        draw("mc-" + m, $(`mp-${m}`), {
          series: pv.vars.map((v, k) => ({ label: v, stroke: palette(k), width: 2, dash: siteSel === "site3" ? [6, 4] : undefined })),
          data: [r.t, ...pv.vars.map((v) => S.column(r, v, scale))],
          tip: true, fmt: (x) => S.fmt(pv.unit === "ratio" ? x / 100 : x, pv.unit, 2),
        });
      }
    }
  }
  setInterval(() => {
    if (chartsDirty) {
      chartsDirty = false;
      try {
        updateCharts();
      } catch (e) {
        console.error(e);
      }
    }
  }, 1000);

  // ------------------------------------------------------------------ render loop
  function render() {
    if (!contract || !state) {
      renderFeed();
      return;
    }
    renderFeed();
    renderBanner();
    try {
      ({ vue: renderOverview, preuve: renderProof, tuyau: renderSettle, alertes: renderAlerts, ia: renderAI, jumeau: renderTwin, machines: renderAAS, site: renderSite })[screen]();
    } catch (e) {
      console.error(e);
    }
    if (screen !== "vue") siteTransitions();
    chartsDirty = true;
  }
  setInterval(() => {
    $("clock").textContent = new Date().toLocaleTimeString("fr-FR", { hour12: false });
  }, 500);

  show(screen);
  connect();
})();
