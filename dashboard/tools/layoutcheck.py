#!/usr/bin/env python3
"""Layout check of the running dashboard with Playwright (Edge or Chrome already installed,
else Playwright's own Chromium): the overview at 1920x1080 and 1600x900, light and dark.

    python dashboard/tools/layoutcheck.py [--url http://localhost:8080] [--screens vue,site]
                                          [--shots docs/runs/2026-11-17 --prefix vue-]

Fails (exit 1, one line per problem) if, on a screen:
  * a text container is clipped (scrollWidth > clientWidth or scrollHeight > clientHeight);
  * two panels / titles overlap (bounding boxes intersect), or two labels of the SVG map do;
  * text is smaller than 14 px, or a key number smaller than 28 px (overview);
  * the overview does not fit the window (page scroll);
  * a number and its unit are joined by a plain space (they must use a non-breaking one);
  * a code identifier (tank_hot_1, T_bot, settlement_sim, UNTOUCHED...) is visible on the overview.
Used by dashboard/tests/test_layout.py (needs the stack and `demo.py sim` running).
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

SIZES = [(1920, 1080), (1600, 900)]
THEMES = ["light", "dark"]

CHECK_JS = r"""
(screen) => {
  const out = { clipped: [], overlaps: [], small: [], scroll: null, nbsp: [], ids: [], mapOverlaps: [] };
  const sec = document.querySelector(`.screen[data-screen="${screen}"]`);
  const roots = [document.querySelector("header.top"), document.getElementById("banner"), sec, document.querySelector("footer.honesty")];
  const skip = (el) => el.closest(".u-tip, #tip, .uplot, svg");
  const visible = (el) => {
    if (el.closest("[hidden]")) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none" && +cs.opacity !== 0;
  };
  const name = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    else if (el.className && typeof el.className === "string") s += "." + el.className.trim().split(/\s+/).slice(0, 2).join(".");
    const t = (el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40);
    return `${s} «${t}»`;
  };
  const ownText = (el) => [...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim());
  // 1. clipped text containers, small text, units, identifiers
  const IDS = /\b(meter_(in|out)_\d|tank_(hot|cold)_\d|heater_\d|pump_\d|chiller_\d|ambient_\d|teg_\d|twin_[a-z_]+\d|settlement_sim|pipe_1\d|T_(top|bot|upper|lower|cold|supply|return|drive|amb)|P_(heater|pump|peltier)|Q_(cold|drive)|UNTOUCHED|TAMPERED)\b/;
  const UNIT = /\d (%|°C|W\b|kW\b|Wh\b|kWh\b|L\/min|s\b|min\b)/;
  for (const root of roots) {
    if (!root) continue;
    for (const el of [root, ...root.querySelectorAll("*")]) {
      if (skip(el) || !ownText(el) || !visible(el)) continue;
      const cs = getComputedStyle(el);
      if (cs.display !== "inline") {
        if (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)
          out.clipped.push(`${name(el)} scroll ${el.scrollWidth}x${el.scrollHeight} > client ${el.clientWidth}x${el.clientHeight}`);
      }
      const r = el.getBoundingClientRect();
      if (r.right > innerWidth + 1 || r.left < -1) out.clipped.push(`${name(el)} outside the window (x ${Math.round(r.left)}..${Math.round(r.right)})`);
      if (root === sec || root.id === "banner") {
        if (parseFloat(cs.fontSize) < 13.95) out.small.push(`${name(el)} ${cs.fontSize}`);
      }
      const txt = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.data).join("");
      if (UNIT.test(txt.replace(/ | /g, "§"))) out.nbsp.push(`${name(el)}`);
      if (root === sec && screen === "vue" && IDS.test(el.textContent)) out.ids.push(`${name(el)}`);
    }
  }
  // 2. overlapping panels / titles (an element never overlaps its own ancestor)
  const boxes = [];
  for (const root of roots) {
    if (!root) continue;
    for (const el of [root, ...root.querySelectorAll(".panel, .kchip, .chart, h1, h2, h3, figcaption, .ph, .legend-line, .periods, .map-hint, .map-legend, .timeline li, .site-tabs, .banner, header.top, footer.honesty")]) {
      if (visible(el) && !skip(el)) boxes.push(el);
    }
  }
  const inter = (a, b) => {
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return w > 1 && h > 1 ? w * h : 0;
  };
  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i], b = boxes[j];
      if (a.contains(b) || b.contains(a)) continue;
      const ar = inter(a.getBoundingClientRect(), b.getBoundingClientRect());
      if (ar > 0) out.overlaps.push(`${name(a)} ∩ ${name(b)} (${Math.round(ar)} px²)`);
    }
  }
  // 3. the SVG map: labels must not overlap, and render at >= 14 px
  if (screen === "vue") {
    const svg = document.getElementById("map");
    const k = svg && svg.getScreenCTM() ? svg.getScreenCTM().a : 1;
    const texts = [...document.querySelectorAll("#map text")].filter((t) => t.textContent.trim() && visible(t));
    for (const t of texts) {
      const px = parseFloat(getComputedStyle(t).fontSize) * k;
      if (px < 13.95) out.small.push(`map text «${t.textContent.trim()}» ${px.toFixed(1)} px`);
      if (UNIT.test(t.textContent.replace(/ | /g, "§"))) out.nbsp.push(`map text «${t.textContent.trim()}»`);
      if (IDS.test(t.textContent)) out.ids.push(`map text «${t.textContent.trim()}»`);
      const r = t.getBoundingClientRect(), s = svg.getBoundingClientRect();
      if (r.left < s.left - 1 || r.right > s.right + 1 || r.top < s.top - 1 || r.bottom > s.bottom + 1) out.clipped.push(`map text «${t.textContent.trim()}» outside the map`);
    }
    // a label is either inside a shape (site name in its square) or clear of it, never half on it
    const shapes = [...document.querySelectorAll("#map .shape, #map .pipe-body")].filter(visible);
    for (const t of texts) {
      const r = t.getBoundingClientRect();
      for (const sh of shapes) {
        const q = sh.getBoundingClientRect();
        const ar = inter(r, q);
        const inside = r.left >= q.left - 1 && r.right <= q.right + 1 && r.top >= q.top - 1 && r.bottom <= q.bottom + 1;
        if (ar > 2 && !inside) out.mapOverlaps.push(`«${t.textContent.trim()}» half on a shape (${sh.closest("[data-node]") ? sh.closest("[data-node]").dataset.node : "?"})`);
      }
    }
    for (let i = 0; i < texts.length; i++)
      for (let j = i + 1; j < texts.length; j++) {
        const ar = inter(texts[i].getBoundingClientRect(), texts[j].getBoundingClientRect());
        if (ar > 2) out.mapOverlaps.push(`«${texts[i].textContent.trim()}» ∩ «${texts[j].textContent.trim()}»`);
      }
    // key numbers
    for (const el of document.querySelectorAll(".kchip .v")) {
      if (/\d/.test(el.textContent) && parseFloat(getComputedStyle(el).fontSize) < 27.95) out.small.push(`key number ${name(el)} ${getComputedStyle(el).fontSize}`);
    }
    for (const t of document.querySelectorAll("#map .t-big")) {
      if (/\d/.test(t.textContent) && parseFloat(getComputedStyle(t).fontSize) * k < 27.95) out.small.push(`key number on the map «${t.textContent}» ${(parseFloat(getComputedStyle(t).fontSize) * k).toFixed(1)} px`);
    }
    const b = document.body;
    if (b.scrollHeight > b.clientHeight + 1 || b.scrollWidth > b.clientWidth + 1) out.scroll = `page ${b.scrollWidth}x${b.scrollHeight} > window ${b.clientWidth}x${b.clientHeight}`;
  } else {
    const b = document.body;
    if (b.scrollWidth > b.clientWidth + 1) out.scroll = `horizontal scroll: ${b.scrollWidth} > ${b.clientWidth}`;
  }
  return out;
}
"""

READY_JS = """() => !!document.querySelector('#kpis .kchip') && !!document.querySelector('#ch-hot canvas')"""


def live(url: str) -> tuple[bool, str]:
    """(True, '') if the dashboard answers and has live data from the simulated (or real) boards."""
    try:
        d = json.loads(urllib.request.urlopen(url.rstrip("/") + "/api/state", timeout=5).read())
    except Exception as e:  # noqa: BLE001
        return False, f"dashboard not reachable at {url} ({type(e).__name__})"
    st = d.get("state", {})
    online = [m for m, x in st.get("machines", {}).items() if x.get("online")]
    if st.get("feed", {}).get("mode") != "nats" or len(online) < 6:
        return False, f"no live data (feed {st.get('feed', {}).get('mode')}, {len(online)} machines online): run demo.py start + sim"
    return True, ""


def launch(p):
    for kw in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
        try:
            return p.chromium.launch(headless=True, **kw)
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("no Chromium-based browser for Playwright (Edge, Chrome or `playwright install chromium`)")


def problems(res: dict) -> list[str]:
    out = []
    for k, label in (("clipped", "clipped"), ("overlaps", "overlap"), ("mapOverlaps", "map overlap"), ("small", "too small"),
                     ("nbsp", "unit without non-breaking space"), ("ids", "code identifier on the overview")):
        out += [f"{label}: {x}" for x in res.get(k) or []]
    if res.get("scroll"):
        out.append("does not fit: " + res["scroll"])
    return out


def run(url: str, screens=("vue",), sizes=SIZES, themes=THEMES, shots: Path | None = None, prefix: str = "",
        wait_s: float = 6.0, before=None) -> dict[str, list[str]]:
    """{"vue light 1920x1080": [problems...], ...}; screenshots in `shots` if given."""
    from playwright.sync_api import sync_playwright

    report = {}
    with sync_playwright() as p:
        browser = launch(p)
        try:
            for w, h in sizes:
                for theme in themes:
                    page = browser.new_page(viewport={"width": w, "height": h})
                    for screen in screens:
                        page.goto(f"{url.rstrip('/')}/?theme={theme}#{screen}")
                        try:
                            page.wait_for_function(READY_JS, timeout=20_000)
                        except Exception:  # noqa: BLE001
                            pass
                        page.wait_for_timeout(int(wait_s * 1000))
                        if before:
                            before(page, screen)
                        res = page.evaluate(CHECK_JS, screen)
                        key = f"{screen} {theme} {w}x{h}"
                        report[key] = problems(res)
                        if shots:
                            shots.mkdir(parents=True, exist_ok=True)
                            page.screenshot(path=str(shots / f"{prefix}{screen}-{theme}-{w}x{h}.png"))
                    page.close()
        finally:
            browser.close()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--screens", default="vue,site")
    ap.add_argument("--themes", default="light,dark")
    ap.add_argument("--sizes", default="1920x1080,1600x900")
    ap.add_argument("--shots", type=Path)
    ap.add_argument("--prefix", default="")
    ap.add_argument("--wait", type=float, default=6.0)
    a = ap.parse_args()
    ok, why = live(a.url)
    if not ok:
        sys.exit(why)
    sizes = [tuple(int(x) for x in s.split("x")) for s in a.sizes.split(",")]
    rep = run(a.url, a.screens.split(","), sizes, a.themes.split(","), a.shots, a.prefix, a.wait)
    bad = 0
    for k, ps in rep.items():
        print(f"{'PASS' if not ps else 'FAIL'}  {k}" + ("" if not ps else f"  ({len(ps)})"))
        for x in ps[:40]:
            print("      " + x)
        bad += len(ps)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
