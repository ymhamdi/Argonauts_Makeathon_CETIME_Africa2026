/* ARGONAUTS éditeur (canvas 2D) : lit/écrit via l'API FastAPI. Toute écriture est validée côté serveur (validator.py). */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const cv = $("cv"), ctx = cv.getContext("2d");
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const CW = 190, CH = 56, PAD = 14, TOP = 40;
  let site = { sites: [], machines: [], links: [] }, spec = { params: {}, templates: {}, carriers: [] };
  let layout = { sites: {}, machines: {} }, tele = {}, rev = null;
  let view = { x: 0, y: 0, k: 1 }, sel = null, tool = "sel", linkFrom = null, drag = null, saveT = null;

  async function api(method, path, body) {
    const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      const d = j.detail || {};
      throw new Error((d.errors || [typeof d === "string" ? d : "erreur " + r.status]).join("\n"));
    }
    return j;
  }
  function say(text) { const m = $("msg"); m.textContent = text; m.style.display = text ? "block" : "none"; if (text) setTimeout(() => (m.style.display = "none"), 9000); }
  async function act(fn) { try { await fn(); say(""); await load(); } catch (e) { say(e.message); await load(); } }

  // ---------- layout : positions sauvegardées, sinon colonnes par site
  function place() {
    site.sites.forEach((s, i) => {
      const L = (layout.sites[s.id] ||= {});
      const ms = site.machines.filter((m) => m.site === s.id);
      if (L.x === undefined) Object.assign(L, { x: 30 + i * (CW + 3 * PAD + 40), y: 30 });
      if (L.w === undefined) L.w = CW + 2 * PAD;
      if (L.h === undefined) L.h = TOP + Math.max(1, ms.length) * (CH + PAD) + PAD;
      ms.forEach((m, k) => { const p = (layout.machines[m.id] ||= {}); if (p.x === undefined) Object.assign(p, { x: L.x + PAD, y: L.y + TOP + k * (CH + PAD) }); });
    });
  }
  const saveLayout = () => { clearTimeout(saveT); saveT = setTimeout(() => api("PUT", "/api/layout", layout).catch(() => {}), 400); };
  async function load() {
    const [s, l] = await Promise.all([api("GET", "/api/site"), api("GET", "/api/layout")]);
    site = s; layout = l; rev = s.rev; place();
    if (sel && !find(sel)) sel = null;
    inspect(); draw();
  }
  const find = (k) => k && (k.t === "m" ? site.machines : k.t === "s" ? site.sites : site.links).find((x) => x.id === k.id);

  // ---------- dessin
  function resize() { const r = cv.getBoundingClientRect(), d = devicePixelRatio || 1; cv.width = r.width * d; cv.height = r.height * d; draw(); }
  const toW = (px, py) => [(px - view.x) / view.k, (py - view.y) / view.k];
  function draw() {
    const d = devicePixelRatio || 1;
    ctx.setTransform(d, 0, 0, d, 0, 0); ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.translate(view.x, view.y); ctx.scale(view.k, view.k);
    ctx.font = "16px Barlow, system-ui, sans-serif"; ctx.textBaseline = "middle";
    for (const s of site.sites) {
      const L = layout.sites[s.id]; if (!L) continue;
      ctx.setLineDash(s.simulated ? [8, 5] : []); ctx.strokeStyle = isSel("s", s.id) ? css("--ink") : css("--ink-2"); ctx.lineWidth = isSel("s", s.id) ? 2.5 : 1.5;
      ctx.strokeRect(L.x, L.y, L.w, L.h); ctx.setLineDash([]);
      ctx.fillStyle = css("--ink"); ctx.font = "600 17px Barlow, system-ui, sans-serif"; ctx.textAlign = "left";
      ctx.fillText(s.name + (s.simulated ? " (simulé)" : ""), L.x + 10, L.y + 18, L.w - 20);
      ctx.fillStyle = css("--ink-2"); ctx.fillRect(L.x + L.w - 10, L.y + L.h - 10, 10, 10); // poignée de redimensionnement
    }
    for (const l of site.links) {
      const a = center(l.from), b = center(l.to); if (!a || !b) continue;
      const bad = !l.ok;
      ctx.strokeStyle = bad ? css("--warning") : css("--link"); ctx.lineWidth = (l.kind === "pipe" ? 4 : 2) + (isSel("l", l.id) ? 2 : 0);
      ctx.setLineDash(l.virtual ? [8, 6] : []); ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.stroke(); ctx.setLineDash([]);
      const ang = Math.atan2(b[1] - a[1], b[0] - a[0]), e = edge(l.to, a, b);
      ctx.fillStyle = ctx.strokeStyle; ctx.beginPath(); ctx.moveTo(...e); ctx.lineTo(e[0] - 12 * Math.cos(ang - 0.4), e[1] - 12 * Math.sin(ang - 0.4)); ctx.lineTo(e[0] - 12 * Math.cos(ang + 0.4), e[1] - 12 * Math.sin(ang + 0.4)); ctx.fill();
      ctx.fillStyle = bad ? css("--warning") : css("--ink-2"); ctx.font = "14px Barlow, system-ui, sans-serif"; ctx.textAlign = "center";
      ctx.fillText(l.carrier + (bad ? " · refusé" : ""), (a[0] + b[0]) / 2, (a[1] + b[1]) / 2 - 10);
    }
    for (const m of site.machines) {
      const p = layout.machines[m.id]; if (!p) continue;
      const t = tele[m.id], on = isSel("m", m.id) || (linkFrom === m.id);
      ctx.fillStyle = css("--bg"); ctx.strokeStyle = on ? css("--ink") : css("--grid"); ctx.lineWidth = on ? 2.5 : 1.5;
      ctx.fillRect(p.x, p.y, CW, CH); ctx.strokeRect(p.x, p.y, CW, CH);
      ctx.fillStyle = css("--ink"); ctx.textAlign = "left"; ctx.font = "600 16px Barlow, system-ui, sans-serif"; ctx.fillText(m.id, p.x + 10, p.y + 17, CW - 20);
      ctx.fillStyle = css("--ink-2"); ctx.font = "14px Barlow, system-ui, sans-serif";
      ctx.fillText(t ? `${t.T_C.toFixed(1)} °C · ${t.Power_W.toFixed(0)} W` : "pas de données", p.x + 10, p.y + 38, CW - 20);
    }
  }
  const isSel = (t, id) => sel && sel.t === t && sel.id === id;
  const center = (id) => { const p = layout.machines[id]; return p ? [p.x + CW / 2, p.y + CH / 2] : null; };
  function edge(id, a, b) { // point d'arrivée au bord de la carte cible
    const p = layout.machines[id], c = [p.x + CW / 2, p.y + CH / 2], dx = a[0] - b[0], dy = a[1] - b[1];
    const s = 1 / Math.max(Math.abs(dx) / (CW / 2 + 3) || 1e-9, Math.abs(dy) / (CH / 2 + 3) || 1e-9);
    return [c[0] + dx * s, c[1] + dy * s];
  }

  // ---------- sélection / hit test
  function hit(wx, wy) {
    for (const m of [...site.machines].reverse()) { const p = layout.machines[m.id]; if (p && wx >= p.x && wx <= p.x + CW && wy >= p.y && wy <= p.y + CH) return { t: "m", id: m.id }; }
    for (const l of site.links) { const a = center(l.from), b = center(l.to); if (a && b && distSeg(wx, wy, a, b) < 8) return { t: "l", id: l.id }; }
    for (const s of [...site.sites].reverse()) { const L = layout.sites[s.id]; if (L && wx >= L.x && wx <= L.x + L.w && wy >= L.y && wy <= L.y + L.h) return { t: "s", id: s.id, grip: wx > L.x + L.w - 16 && wy > L.y + L.h - 16 }; }
    return null;
  }
  function distSeg(x, y, a, b) { const dx = b[0] - a[0], dy = b[1] - a[1], u = Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy || 1))); return Math.hypot(x - a[0] - u * dx, y - a[1] - u * dy); }
  const siteAt = (wx, wy) => site.sites.find((s) => { const L = layout.sites[s.id]; return wx >= L.x && wx <= L.x + L.w && wy >= L.y && wy <= L.y + L.h; });

  cv.addEventListener("pointerdown", (e) => {
    const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, [wx, wy] = toW(px, py), h = hit(wx, wy);
    cv.setPointerCapture(e.pointerId);
    if (tool === "link") {
      if (h && h.t === "m") {
        if (!linkFrom) linkFrom = h.id;
        else if (linkFrom !== h.id) { const from = linkFrom; linkFrom = null; newLink(from, h.id); }
      } else linkFrom = null;
      draw(); return;
    }
    sel = h; inspect();
    if (!h) drag = { kind: "pan", px, py, vx: view.x, vy: view.y };
    else if (h.t === "m") drag = { kind: "m", id: h.id, ox: wx - layout.machines[h.id].x, oy: wy - layout.machines[h.id].y, moved: false };
    else if (h.t === "s") { const L = layout.sites[h.id]; drag = { kind: h.grip ? "grip" : "s", id: h.id, wx, wy, L: { ...L }, ms: site.machines.filter((m) => m.site === h.id).map((m) => [m.id, { ...layout.machines[m.id] }]) }; }
    draw();
  });
  cv.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, [wx, wy] = toW(px, py);
    if (drag.kind === "pan") { view.x = drag.vx + px - drag.px; view.y = drag.vy + py - drag.py; }
    else if (drag.kind === "m") { Object.assign(layout.machines[drag.id], { x: wx - drag.ox, y: wy - drag.oy }); drag.moved = true; }
    else if (drag.kind === "s") { const L = layout.sites[drag.id], dx = wx - drag.wx, dy = wy - drag.wy; L.x = drag.L.x + dx; L.y = drag.L.y + dy; for (const [id, p] of drag.ms) Object.assign(layout.machines[id], { x: p.x + dx, y: p.y + dy }); }
    else if (drag.kind === "grip") { const L = layout.sites[drag.id]; L.w = Math.max(CW + 2 * PAD, drag.L.w + wx - drag.wx); L.h = Math.max(TOP + CH + PAD, drag.L.h + wy - drag.wy); }
    draw();
  });
  cv.addEventListener("pointerup", (e) => {
    const d = drag; drag = null; if (!d || d.kind === "pan") return;
    if (d.kind === "m" && d.moved) { // déposé dans un autre site : changement de site (validé par le serveur)
      const r = cv.getBoundingClientRect(), [wx, wy] = toW(e.clientX - r.left, e.clientY - r.top), s = siteAt(wx, wy), m = site.machines.find((x) => x.id === d.id);
      if (s && s.id !== m.site) return act(() => api("PATCH", "/api/machines/" + d.id, { site: s.id }).then(saveLayout));
    }
    saveLayout();
  });
  cv.addEventListener("wheel", (e) => {
    e.preventDefault(); const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
    const k = Math.max(0.3, Math.min(3, view.k * (e.deltaY < 0 ? 1.1 : 1 / 1.1)));
    view.x = px - ((px - view.x) / view.k) * k; view.y = py - ((py - view.y) / view.k) * k; view.k = k; draw();
  }, { passive: false });
  window.addEventListener("keydown", (e) => { if (e.key === "Delete" && sel && !/INPUT|SELECT/.test(document.activeElement.tagName)) del(sel); if (e.key === "Escape") { linkFrom = null; setTool("sel"); } });

  // ---------- dialogue
  function ask(title, fields) {
    return new Promise((res) => {
      const dlg = $("dlg"), f = $("dform");
      f.innerHTML = `<h3>${esc(title)}</h3>` + fields.map((x) => `<label>${esc(x.label)}</label>` + (x.options
        ? `<select name="${x.name}">${x.options.map((o) => `<option value="${esc(o[0])}"${o[0] === x.value ? " selected" : ""}>${esc(o[1])}</option>`).join("")}</select>`
        : x.type === "checkbox" ? `<input type="checkbox" name="${x.name}" style="width:auto"${x.value ? " checked" : ""}>` : `<input name="${x.name}" value="${esc(x.value ?? "")}">`)).join("")
        + `<p style="display:flex;gap:8px;margin-top:12px"><button value="ok">Valider</button><button value="no" formnovalidate>Annuler</button></p>`;
      dlg.onclose = () => res(dlg.returnValue === "ok" ? Object.fromEntries(fields.map((x) => [x.name, x.type === "checkbox" ? f.elements[x.name].checked : f.elements[x.name].value.trim()])) : null);
      dlg.returnValue = ""; dlg.showModal();
    });
  }
  const uid = (base, list) => { let i = 1; while (list.some((x) => x.id === `${base}_${i}`)) i++; return `${base}_${i}`; };

  async function newSite() {
    const v = await ask("Nouveau site", [{ name: "id", label: "Identifiant", value: uid("site", site.sites) }, { name: "name", label: "Nom", value: "" }, { name: "simulated", label: "Site simulé (jumeau numérique)", type: "checkbox" }]);
    if (v) act(() => api("POST", "/api/sites", { id: v.id, name: v.name || v.id, simulated: v.simulated }));
  }
  async function newMachine() {
    if (!site.sites.length) return say("Créer d'abord un site.");
    const types = Object.keys(spec.templates);
    const v = await ask("Nouvelle machine", [
      { name: "type", label: "Type", options: types.map((t) => [t, t]), value: types[0] },
      { name: "id", label: "Identifiant", value: "" },
      { name: "site", label: "Site", options: site.sites.map((s) => [s.id, s.name]), value: (find(sel) && sel.t === "s" ? sel.id : site.sites[0].id) },
    ]);
    if (!v) return;
    const id = v.id || uid(v.type, site.machines);
    act(async () => {
      await api("POST", "/api/machines", { id, site: v.site, type: v.type }); // porteurs et paramètres par défaut du type
      const L = layout.sites[v.site], n = site.machines.filter((m) => m.site === v.site).length;
      layout.machines[id] = { x: L.x + PAD, y: L.y + TOP + n * (CH + PAD) }; L.h = Math.max(L.h, TOP + (n + 1) * (CH + PAD) + PAD); saveLayout();
      sel = { t: "m", id };
    });
  }
  async function newLink(from, to) {
    const a = site.machines.find((m) => m.id === from), b = site.machines.find((m) => m.id === to);
    const sa = site.sites.find((s) => s.id === a.site), sb = site.sites.find((s) => s.id === b.site);
    const v = await ask(`Lien ${from} → ${to}`, [
      { name: "carrier", label: "Porteur", options: spec.carriers.map((c) => [c, c]), value: a.carrier_out || spec.carriers[0] },
      { name: "kind", label: "Type", options: [["internal", "internal"], ["pipe", "pipe (tuyau)"]], value: a.site === b.site ? "internal" : "pipe" },
      { name: "loss", label: "Pertes tolérées (%) — tuyau seulement", value: "5" },
      { name: "virtual", label: "Virtuel (touche un site simulé)", type: "checkbox", value: !!(sa.simulated || sb.simulated) },
    ]);
    if (!v) return;
    const body = { id: uid("link", site.links), from, to, carrier: v.carrier, kind: v.kind, virtual: v.virtual || undefined };
    if (v.kind === "pipe") body.loss_tolerance_pct = Number(v.loss);
    act(() => api("POST", "/api/links", body));
  }
  async function del(k) {
    const what = k.t === "m" ? `la machine ${k.id} et ses liens` : k.t === "s" ? `le site ${k.id} et toutes ses machines` : `le lien ${k.id}`;
    if (!confirm(`Supprimer ${what} ?`)) return;
    act(() => api("DELETE", k.t === "m" ? "/api/machines/" + k.id : k.t === "s" ? "/api/sites/" + k.id + "?cascade=true" : "/api/links/" + k.id).then(() => { sel = null; }));
  }

  // ---------- inspecteur
  function inspect() {
    const el = $("insp"), o = find(sel);
    if (!o) { el.innerHTML = '<p class="hint">Cliquer sur une machine, un site ou un lien.</p>'; return; }
    if (sel.t === "m") {
      const ps = Object.entries(o.params || {});
      el.innerHTML = `<h3>${esc(o.id)}</h3><p class="hint">${esc(o.type)} · site ${esc(o.site)} · ${esc(o.carrier_in || "–")} → ${esc(o.carrier_out || "–")}</p>
        <h4>Valeurs en direct</h4><table id="live"></table>
        <h4>Paramètres</h4><table>${ps.map(([k, p]) => `<tr><td>${esc(k)} <span class="hint">${esc(p.unit)}</span></td><td style="width:90px"><input data-p="${esc(k)}" value="${esc(p.value)}"></td></tr>`).join("")}</table>
        <p style="display:flex;gap:8px"><button id="save">Enregistrer</button><button id="rm" class="danger">Supprimer</button></p>
        <p class="hint">OPC UA : Objects/Argonauts/${esc(o.site)}/${esc(o.id)}/Telemetry</p>`;
      $("save").onclick = () => act(() => api("PATCH", "/api/machines/" + o.id, { params: Object.fromEntries([...el.querySelectorAll("[data-p]")].map((i) => [i.dataset.p, { value: Number(i.value), unit: o.params[i.dataset.p].unit }])) }));
      $("rm").onclick = () => del(sel); liveValues();
    } else if (sel.t === "s") {
      el.innerHTML = `<h3>${esc(o.name)}</h3><p class="hint">${esc(o.id)}${o.simulated ? " · simulé" : ""} · ${site.machines.filter((m) => m.site === o.id).length} machine(s)</p>
        <label>Nom</label><input id="sn" value="${esc(o.name)}"><label><input type="checkbox" id="ss" style="width:auto"${o.simulated ? " checked" : ""}> Simulé</label>
        <p style="display:flex;gap:8px"><button id="save">Enregistrer</button><button id="rm" class="danger">Supprimer</button></p>`;
      $("save").onclick = () => act(() => api("PATCH", "/api/sites/" + o.id, { name: $("sn").value, simulated: $("ss").checked }));
      $("rm").onclick = () => del(sel);
    } else {
      el.innerHTML = `<h3>${esc(o.id)}</h3><p>${esc(o.from)} → ${esc(o.to)}<br>${esc(o.carrier)} · ${esc(o.kind)}${o.virtual ? " · virtuel" : ""}</p>
        ${o.ok ? "" : `<p style="color:var(--warning)">${o.errors.map(esc).join("<br>")}</p>`}<button id="rm" class="danger">Supprimer</button>`;
      $("rm").onclick = () => del(sel);
    }
  }
  function liveValues() {
    const t = $("live"); if (!t || !sel || sel.t !== "m") return;
    const v = tele[sel.id];
    t.innerHTML = v ? Object.entries(v).map(([k, x]) => `<tr><td>${k}</td><td class="num" style="text-align:right">${typeof x === "number" ? x.toFixed(2) : x}</td></tr>`).join("") : '<tr><td class="hint">pas de données OPC UA</td></tr>';
  }

  // ---------- boucle
  async function poll() {
    try {
      const t = await api("GET", "/api/telemetry"); tele = t.machines || {};
      $("conn").textContent = "en direct (OPC UA, valeurs simulées)"; $("conn").className = "conn";
      if (rev !== null && t.rev !== rev) await load();
    } catch (e) { $("conn").textContent = "reconnexion…"; $("conn").className = "conn down"; }
    liveValues(); draw(); setTimeout(poll, 1000);
  }
  function setTool(t) { tool = t; linkFrom = null; $("t-sel").className = t === "sel" ? "on" : ""; $("t-link").className = t === "link" ? "on" : ""; $("hint").textContent = t === "link" ? "Cliquer la machine source puis la machine cible (Échap pour annuler)" : "Glisser pour déplacer · molette = zoom · fond = déplacer la vue · clic sur une machine = valeurs en direct"; draw(); }
  $("t-sel").onclick = () => setTool("sel"); $("t-link").onclick = () => setTool("link");
  $("b-site").onclick = newSite; $("b-mach").onclick = newMachine;
  window.addEventListener("resize", resize);
  (async () => { try { spec = await api("GET", "/api/spec"); await load(); } catch (e) { say(e.message); } resize(); poll(); })();
})();
