/* ARGONAUTS dashboard: polls /api/site and /api/telemetry -> store.js -> one screen. Read-only: it never writes. */
(function () {
  "use strict";
  const cfg = Object.assign({}, window.ARGO_DASH);
  for (const [k, v] of new URLSearchParams(location.search)) {
    if (!(k in cfg)) continue;
    const cur = cfg[k];
    if (typeof cur === "object") continue; // nested settings stay in config.js
    cfg[k] = typeof cur === "number" ? Number(v) : typeof cur === "boolean" ? !["0", "false", "no"].includes(v) : v;
  }
  const { createStore, typeLabel, carrierLabel } = window.ArgoStore;
  const store = createStore({ historyS: cfg.historyS, rules: cfg.rules });
  const $ = (id) => document.getElementById(id);
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const hhmmss = (t) => (typeof t === "number" ? new Date(t * 1000).toISOString().slice(11, 19) : "--:--:--");
  const fmt = (x, d) => (typeof x === "number" && Number.isFinite(x) ? x.toFixed(d) : "–");

  // ------------------------------------------------------------------ connection (polling)
  function setConn(live) {
    $("conn").textContent = live ? "en direct" : "reconnexion…";
    $("conn").className = live ? "conn" : "conn down";
  }
  async function getJSON(path) {
    const r = await fetch(cfg.api + path, { cache: "no-store" });
    if (!r.ok) throw new Error(path + " " + r.status);
    return r.json();
  }
  async function poll() {
    try {
      if (!store.loaded) {
        store.setSite(await getJSON("/api/site"));
        buildPlant();
      }
      const tele = await getJSON("/api/telemetry");
      if (tele.rev !== undefined && store.rev !== undefined && tele.rev !== store.rev) return location.reload(); // config modifiee dans l'editeur
      store.rev = tele.rev;
      store.ingest(tele);
      setConn(true);
    } catch (e) {
      setConn(false);
    }
    render();
    setTimeout(poll, cfg.pollMs);
  }

  // ------------------------------------------------------------------ plant diagram (SVG)
  // The viewBox follows the panel's pixel size (1 unit = 1 px), so text stays readable at any resolution.
  // One frame per site, one card per machine; links join the cards (same column: vertical, between sites: across the gap).
  const NS = "http://www.w3.org/2000/svg";
  const plant = $("plant");
  const el = (tag, attrs = {}, parent = plant) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    parent.appendChild(e);
    return e;
  };
  const siteTitle = (name) => String(name).replace(/^Node\s*(\d+)\s*-\s*/i, "Nœud $1 · ");
  let geo = {}; // machine id -> {x, y, w, h, site, k}
  let mEls = {}; // machine id -> {g, card, circle, square, label, val}
  let lEls = {}; // link id -> {path, text}
  let layer = null;
  let builtFor = "";

  function buildPlant() {
    const W = Math.max(300, Math.round(plant.clientWidth));
    const H = Math.max(200, Math.round(plant.clientHeight));
    builtFor = `${W}x${H}`;
    plant.setAttribute("viewBox", `0 0 ${W} ${H}`);
    for (const n of Array.from(plant.querySelectorAll(":scope > g"))) n.remove();
    geo = {}; mEls = {}; lEls = {};
    const small = W < 760 || H < 330;
    const n = Math.max(1, store.sites.length);
    const per = store.sites.map((s) => store.order.filter((id) => store.machines[id].site === s.id));
    const maxCount = Math.max(1, ...per.map((a) => a.length));
    const gapX = Math.max(small ? 36 : 56, W * 0.05);
    const fw = Math.min(380, (W - (n - 1) * gapX) / n);
    const x0 = (W - (n * fw + (n - 1) * gapX)) / 2;
    const y0 = small ? 40 : 56;
    const avail = H - y0 - 10;
    const step = Math.min(96, avail / maxCount);
    const ch = Math.max(36, Math.min(60, step - (small ? 8 : 14)));
    const frames = el("g", { class: "frames" });
    store.sites.forEach((s, i) => {
      const fx = x0 + i * (fw + gapX);
      el("rect", { x: fx, y: 2, width: fw, height: H - 4, rx: 4, class: "frame" + (s.simulated ? " sim" : "") }, frames);
      const title = el("text", { x: fx + fw / 2, y: small ? 22 : 30, "text-anchor": "middle", class: "site-title" }, frames);
      const cw = small ? 7.6 : 10.2; // rough px per character of the title font
      const fit = Math.floor((fw - 16) / cw);
      let name = siteTitle(s.name) + (s.simulated ? " (simulé)" : "");
      if (name.length > fit) name = siteTitle(s.name); // the dashed frame already says "simulated"
      title.textContent = name.length > fit ? name.slice(0, Math.max(1, fit - 1)) + "…" : name;
      per[i].forEach((id, k) => (geo[id] = { x: fx + 12, y: y0 + k * step, w: fw - 24, h: ch, site: i, k }));
    });
    layer = { links: el("g", { class: "links" }), mach: el("g", { class: "machines" }) };
    for (const l of store.links) {
      const path = el("path", { "data-link": l.id, fill: "none" }, layer.links);
      const text = el("text", { class: "link-label", "text-anchor": "middle", "dominant-baseline": "central" }, layer.links);
      lEls[l.id] = { path, text };
    }
    for (const id of store.order) {
      const gm = geo[id];
      if (!gm) continue;
      const g = el("g", { "data-machine": id }, layer.mach);
      const card = el("rect", { x: gm.x, y: gm.y, width: gm.w, height: gm.h, rx: 3, class: "card" }, g);
      const cy = gm.y + gm.h / 2;
      const circle = el("circle", { cx: gm.x + 22, cy, r: 11, class: "mk-sim", visibility: "hidden" }, g);
      const square = el("rect", { x: gm.x + 11, y: cy - 11, width: 22, height: 22, class: "mk-hw", visibility: "hidden" }, g);
      const label = el("text", { x: gm.x + 46, y: cy - (gm.h >= 44 ? 9 : 7), class: "m-label", "dominant-baseline": "central" }, g);
      label.textContent = id;
      const val = el("text", { x: gm.x + 46, y: cy + (gm.h >= 44 ? 11 : 9), class: "m-val num", "dominant-baseline": "central" }, g);
      mEls[id] = { g, card, circle, square, label, val };
    }
    layoutLinks(small);
  }

  /** Path of a link between two cards. */
  function linkPath(a, b) {
    const sameSite = a.site === b.site;
    if (sameSite && Math.abs(a.k - b.k) === 1) { // neighbours in a column: vertical, on the marker axis
      const x = a.x + 22;
      const down = b.y > a.y;
      const y1 = down ? a.y + a.h + 1 : a.y - 1;
      const y2 = down ? b.y - 3 : b.y + b.h + 3;
      return { d: `M${x},${y1} L${x},${y2}`, mid: [x, (y1 + y2) / 2], gap: Math.abs(y2 - y1) };
    }
    if (sameSite) { // skips machines in between: goes round them on the right of the cards
      const xr = a.x + a.w;
      const ya = a.y + a.h / 2;
      const yb = b.y + b.h / 2;
      return { d: `M${xr + 1},${ya} C${xr + 18},${ya} ${xr + 18},${yb} ${xr + 4},${yb}`, mid: null, gap: 0 };
    }
    const right = b.site > a.site; // between sites: from the facing edges
    const x1 = right ? a.x + a.w + 1 : a.x - 1;
    const x2 = right ? b.x - 4 : b.x + b.w + 4;
    const y1 = a.y + a.h / 2;
    const y2 = b.y + b.h / 2;
    return { d: `M${x1},${y1} L${x2},${y2}`, mid: [(x1 + x2) / 2, (y1 + y2) / 2], gap: 99 };
  }
  let linkGeo = {};
  function layoutLinks() {
    linkGeo = {};
    for (const l of store.links) {
      const a = geo[l.from];
      const b = geo[l.to];
      if (!a || !b || !lEls[l.id]) continue;
      linkGeo[l.id] = linkPath(a, b);
      lEls[l.id].path.setAttribute("d", linkGeo[l.id].d);
    }
  }

  function renderPlant() {
    if (!store.loaded || !layer) return;
    if (`${Math.max(300, Math.round(plant.clientWidth))}x${Math.max(200, Math.round(plant.clientHeight))}` !== builtFor) buildPlant();
    for (const l of store.links) {
      const e = lEls[l.id];
      const g = linkGeo[l.id];
      if (!e || !g) continue;
      const st = store.linkStatus(l);
      const cut = st !== "up";
      e.path.setAttribute("class", (cut ? "ln-cut" : "ln-up") + (l.kind === "pipe" ? " pipe" : "") + (l.virtual && !cut ? " virtual" : ""));
      e.path.setAttribute("marker-end", `url(#${cut ? "arr-cut" : "arr-up"})`);
      const word = carrierLabel(l.carrier) + (l.virtual ? " · virtuel" : "");
      const text = st === "invalid" ? `${carrierLabel(l.carrier)} · refusé` : st === "down" ? `${carrierLabel(l.carrier)} · coupé` : word;
      // a label only where there is room (between sites, or a tall gap); abnormal links are always labelled
      const room = g.mid && (g.gap >= 26 || cut);
      e.text.textContent = room ? text : "";
      if (g.mid) {
        const vertical = g.gap !== 99;
        e.text.setAttribute("x", (g.mid[0] + (vertical ? 8 : 0)).toFixed(1));
        e.text.setAttribute("y", (g.mid[1] - (vertical ? 0 : 10)).toFixed(1));
        e.text.setAttribute("text-anchor", vertical ? "start" : "middle");
      }
      e.text.setAttribute("class", "link-label" + (cut ? " cut" : ""));
    }
    const tones = new Set();
    for (const id of store.order) {
      const m = store.machines[id];
      const e = mEls[id];
      if (!e) continue;
      const tone = store.toneOf(id);
      if (tone) tones.add(tone);
      const silent = m.tele && store.isStale(id);
      e.g.setAttribute("class", (tone ? `tone-${tone}` : "") + (silent ? " silent" : ""));
      const twin = m.tele ? !!m.tele.Simulated : m.siteSimulated;
      e.circle.setAttribute("visibility", twin ? "visible" : "hidden");
      e.square.setAttribute("visibility", twin ? "hidden" : "visible");
      const t = m.tele;
      e.val.textContent = t && !silent ? `${fmt(t.T_C, 1)} °C · ${fmt(t.Power_W, 0)} W` : "pas de données";
    }
    for (const t of ["caution", "warning"]) $("lg-" + t).hidden = !tones.has(t);
    $("lg-cut").hidden = !store.links.some((l) => store.linkStatus(l) !== "up");
    for (const id of store.order) if (store.toneOf(id) && mEls[id]) layer.mach.appendChild(mEls[id].g); // abnormal on top
  }

  // ------------------------------------------------------------------ events
  let lastTimelineKey = "";
  function renderEvents() {
    const s = store.summary();
    $("summary").textContent = store.loaded
      ? `${s.machines} machines : ${s.online} en ligne, ${s.abnormal} hors normale. ${s.linksUp} liens actifs sur ${s.links}.`
      : "";
    const lines = store.events.slice(0, cfg.timelineLines);
    const key = lines.map((l) => l.t + l.text).join("|") + "|" + Math.floor((store.latestT || 0) / 30) + "|" + s.machines;
    if (key === lastTimelineKey) return;
    lastTimelineKey = key;
    if (!lines.length) {
      $("timeline").innerHTML = `<li class="empty">${store.loaded ? `Surveillance de ${store.order.length} machines. Aucune anomalie.` : "En attente du serveur…"}</li>`;
      return;
    }
    const now = store.latestT || 0;
    $("timeline").innerHTML = lines
      .map((l) => {
        const old = now - l.t > 180 ? " old" : "";
        const tone = l.tone && !old ? ` tone-${l.tone}` : "";
        return `<li class="${tone}${old}"><time class="num">${hhmmss(l.t)}</time><span>${esc(l.text)}</span></li>`;
      })
      .join("");
  }

  // ------------------------------------------------------------------ machine in focus
  let follow = cfg.fallback;
  const ranges = { temp: [0, 60], power: [0, 1] };
  function makePlot(elm, series, yRange) {
    const axis = () => ({
      stroke: css("--ink-2"),
      grid: { stroke: css("--grid"), width: 1 },
      ticks: { stroke: css("--grid") },
      font: "15px Barlow, system-ui, sans-serif",
    });
    const utc = (splits) => splits.map((t) => new Date(t * 1000).toISOString().slice(11, 19));
    const u = new uPlot(
      {
        width: elm.clientWidth || 500,
        height: elm.clientHeight || 200,
        legend: { show: false },
        cursor: { show: false },
        tzDate: (ts) => uPlot.tzDate(new Date(ts * 1e3), "Etc/UTC"),
        scales: { x: { time: true }, y: { range: yRange } },
        axes: [
          Object.assign(axis(), { values: (u, splits) => utc(splits), space: 110, grid: { show: false } }),
          Object.assign({ size: 52 }, axis()),
        ],
        series: [{}, ...series],
      },
      [[], ...series.map(() => [])],
      elm,
    );
    new ResizeObserver(() => {
      if (elm.clientWidth > 0) u.setSize({ width: elm.clientWidth, height: Math.max(120, elm.clientHeight) });
    }).observe(elm);
    return u;
  }
  const line = (stroke, extra = {}) => Object.assign({ stroke, width: 2.5, points: { show: false }, spanGaps: false }, extra);
  const plots = {
    temp: makePlot($("plot-temp"), [line(css("--ink")), line(css("--ink-2"), { width: 1.5, dash: [8, 6] })], () => ranges.temp),
    power: makePlot($("plot-power"), [line(css("--ink")), line(css("--ink-2"), { width: 1.5, dash: [8, 6] })], () => ranges.power),
  };
  function windowed(ring, from) {
    let i = 0;
    while (i < ring.t.length && ring.t[i] < from) i++;
    return [ring.t.slice(i), ring.v.slice(i)];
  }
  const span = (vals, lo, hi, minSpan) => {
    if (!vals.length && !Number.isFinite(lo)) return [0, 60]; // nothing to scale on yet
    let a = Math.min(lo, ...vals);
    let b = Math.max(hi, ...vals);
    if (b - a < minSpan) { const c = (a + b) / 2; a = c - minSpan / 2; b = c + minSpan / 2; }
    return [a, b];
  };

  function chooseFollow() {
    if (cfg.follow && store.machines[cfg.follow]) return cfg.follow;
    if (store.toneOf(follow) === "warning") return follow; // stay on a machine while it is in fault
    return store.atRisk(cfg.fallback);
  }

  function renderFocus() {
    if (!store.loaded) return;
    follow = chooseFollow();
    const m = store.machines[follow];
    if (!m) return;
    const tone = store.toneOf(follow);
    $("focus-id").textContent = follow;
    $("who-label").textContent = tone ? "Machine à surveiller" : "Suivi";
    $("focus-state").textContent = store.stateWord(follow);
    $("focus-state").className = "focus-state" + (tone ? ` tone-${tone}` : "");
    $("focus-reason").textContent = m.assess.reason && m.assess.word !== "hors ligne" ? m.assess.reason : "";
    $("focus-meta").textContent = `${typeLabel(m.type)} · ${siteTitle(store.siteName(m.site))}`;

    const tout = m.params.T_out_C ? m.params.T_out_C.value : null;
    const pnom = m.params.P_nom_W ? m.params.P_nom_W.value : null;
    const now = store.latestT;
    const first = m.series.T_C.t.length ? m.series.T_C.t[0] : null;
    const from = now === null ? 0 : Math.max(now - cfg.windowS, first === null ? now - cfg.windowS : Math.min(first, now - 10));
    const edge = (xs) => (now === null ? xs : [from, ...xs, now]);
    const gap = (ys) => (now === null ? ys : [null, ...ys, null]);

    const [tt, tv] = windowed(m.series.T_C, from);
    ranges.temp = span(tv, tout === null ? Infinity : tout, tout === null ? -Infinity : tout, 10).map((x, i) => x + (i ? 4 : -4));
    plots.temp.setData([edge(tt), gap(tv), edge(tt).map(() => tout)]);
    plots.temp.setScale("y", { min: ranges.temp[0], max: ranges.temp[1] });
    $("temp-note").textContent = tout === null ? "" : `pointillés : consigne ${tout} °C`;

    const [pt, pvv] = windowed(m.series.Power_W, from);
    const top = Math.max(pnom || 0, ...pvv, 1) * 1.2;
    ranges.power = [0, top];
    plots.power.setData([edge(pt), gap(pvv), edge(pt).map(() => (pnom ? pnom : null))]);
    plots.power.setScale("y", { min: 0, max: top });
    $("power-note").textContent = pnom ? `pointillés : puissance nominale ${pnom} W` : "pas de puissance nominale déclarée";
    if (now !== null) for (const u of [plots.temp, plots.power]) u.setScale("x", { min: from, max: now });
  }

  // ------------------------------------------------------------------ header, footer, loop
  function renderHeader() {
    const t = store.latestT;
    $("clock").textContent = (t === null ? new Date().toISOString().slice(11, 19) : hhmmss(t)) + " UTC";
  }
  function renderFooter() {
    $("honesty").textContent =
      store.source === "sim"
        ? "Télémétrie simulée par le serveur (SimSource, calculée à partir de site.json) : ce ne sont pas des mesures. Carré plein : machine du rig. Cercle creux : jumeau numérique."
        : "Carré plein : machine du rig. Cercle creux : jumeau numérique.";
  }
  function render() {
    store.refresh();
    renderHeader();
    renderPlant();
    renderEvents();
    renderFocus();
    renderFooter();
  }
  window.__argo = { store, cfg, plots }; // for screenshot scripts and debugging
  poll();
})();
