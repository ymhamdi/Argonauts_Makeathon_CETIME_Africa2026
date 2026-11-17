#!/usr/bin/env python3
"""Live check of the overview against the demos: for tamper, overclaim, netcut and divergence,
how long until each shows in the timeline, on the map (outline / colour) and in its chart or
indicator; screenshots of the overview (light + dark: normal, during overclaim, during netcut)
and the layout check (dashboard/tools/layoutcheck.py) in those states.

    python dashboard/tools/verify_live.py --out docs/runs/2026-11-17   (stack + sim running)

Each demo is launched as `python scripts/demo.py <demo>` in its own process (on Windows through
WMI, so it outlives the calling shell); its output goes to <out>/demo-<name>.txt.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layoutcheck  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
EVENTS = ROOT / "gateway" / "data" / "demo" / "events.jsonl"

PROBE = """() => {
  const q = (s) => document.querySelector(s);
  const txt = (s) => (q(s) ? q(s).textContent : "");
  return {
    tl: [...document.querySelectorAll('#timeline li')].map((e) => e.textContent),
    cls: Object.fromEntries([...document.querySelectorAll('#map [data-node]')].map((g) => [g.dataset.node, g.getAttribute('class')])),
    chips: [...document.querySelectorAll('#periods .p')].map((e) => e.className + ' ' + e.textContent),
    cap: { hot: txt('#cap-hot'), cold: txt('#cap-cold'), pipe: txt('#cap-pipe'), twin: txt('#cap-twin') },
    rej: txt('#k-rej .v'), label: txt('#p-label'), banner: txt('#banner'),
  };
}"""


def frnum(s: str) -> list[float]:
    return [float(x.replace(",", ".").replace(" ", "")) for x in re.findall(r"\d+(?:,\d+)?", s.replace(" ", ""))]


def launch(demo: str, log: Path) -> Path:
    done = log.with_suffix(".done")
    done.unlink(missing_ok=True)
    line = f'cd /d "{ROOT}" && "{PY}" scripts\\demo.py {demo} > "{log}" 2>&1 & echo done > "{done}"'
    if os.name == "nt":
        ps = (f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
              f"@{{CommandLine='cmd.exe /c \"{line}\"'; CurrentDirectory='{ROOT}'}} | Out-Null")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    else:
        subprocess.Popen(["sh", "-c", f'cd "{ROOT}" && "{PY}" scripts/demo.py {demo} > "{log}" 2>&1; touch "{done}"'],
                         start_new_session=True)
    return done


def first_reject_ts(url: str, since: float) -> float | None:
    """When the gateway published the first rejection after `since` (the tamper demo's start)."""
    import urllib.request
    try:
        st = json.loads(urllib.request.urlopen(url.rstrip("/") + "/api/state", timeout=5).read())["state"]
    except Exception:  # noqa: BLE001
        return None
    ts = [r["ts"] / 1000 for r in st.get("rejects", []) if r.get("ts", 0) / 1000 >= since]
    return min(ts) if ts else None


def event_ts(kind: str, phase: str | None, since: float) -> float | None:
    try:
        for line in EVENTS.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e.get("kind") == kind and (phase is None or e.get("phase") == phase) and e.get("ts", 0) / 1000 >= since:
                return e["ts"] / 1000
    except (OSError, ValueError):
        pass
    return None


# per demo: the start event, and the three checks (timeline, map, chart / indicator) on a probe
def checks(base: dict):
    new = lambda p, rx: any(re.search(rx, t) for t in p["tl"] if t not in base["tl"])  # noqa: E731
    rej0 = int((frnum(base["rej"]) or [0])[0])
    return {
        "tamper": ((None, None), {
            "timeline": lambda p: new(p, r"paquets? rejetés?"),
            "map": lambda p: "st-alert" in p["cls"].get("gw", ""),
            "indicator": lambda p: int((frnum(p["rej"]) or [0])[0]) > rej0,
        }),
        "overclaim": (("overclaim", "début"), {
            "timeline": lambda p: new(p, r"ÉCART"),
            "map": lambda p: "alert" in p["cls"].get("pipe", ""),
            "chart": lambda p: any("s-mismatch" in c for c in p["chips"]),
        }),
        "netcut": (("netcut", "coupure"), {
            "timeline": lambda p: new(p, r"site2 hors ligne"),
            "map": lambda p: "st-offline" in p["cls"].get("site2", ""),
            "chart": lambda p: "il y a" in p["cap"]["cold"],
        }),
        "divergence": (("divergence", "début"), {
            "timeline": lambda p: new(p, r"Jumeau ≠ réel"),
            "map": lambda p: "st-alert" in p["cls"].get("site3", ""),
            "chart": lambda p: (frnum(p["cap"]["twin"]) or [0])[0] > 2.0,
        }),
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--demos", default="tamper,overclaim,netcut,divergence")
    a = ap.parse_args()
    ok, why = layoutcheck.live(a.url)
    if not ok:
        sys.exit(why)
    a.out.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright

    lines: list[str] = []

    def say(s: str) -> None:
        print(s, flush=True)
        lines.append(s)

    with sync_playwright() as pw:
        browser = layoutcheck.launch(pw)
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(f"{a.url}/?theme=light#vue")
        page.wait_for_function(layoutcheck.READY_JS, timeout=30_000)
        page.wait_for_timeout(6000)

        def theme(t: str) -> None:
            if page.evaluate("document.documentElement.dataset.theme") != t:
                page.click("#theme")
                page.wait_for_timeout(2500)

        def shots(tag: str) -> None:
            for t, fr in (("light", "clair"), ("dark", "sombre")):
                theme(t)
                page.screenshot(path=str(a.out / f"vue-{tag}-{fr}.png"))
                for w, h in layoutcheck.SIZES:
                    page.set_viewport_size({"width": w, "height": h})
                    page.wait_for_timeout(1500)
                    probs = layoutcheck.problems(page.evaluate(layoutcheck.CHECK_JS, "vue"))
                    say(f"      layout {tag} {t} {w}x{h}: {'PASS' if not probs else 'FAIL ' + '; '.join(probs[:5])}")
                page.set_viewport_size({"width": 1920, "height": 1080})
            theme("light")

        say(f"overview at {a.url}, {time.strftime('%Y-%m-%d %H:%M:%S')}")
        shots("normal")
        for demo in a.demos.split(","):
            base = page.evaluate(PROBE)
            (kind, phase), conds = checks(base)[demo]
            t_launch = time.time()
            done = launch(demo, a.out / f"demo-{demo}.txt")
            say(f"\n=== {demo} ===")
            seen: dict[str, float] = {}
            shot_taken = False
            t0 = None
            while time.time() - t_launch < 300:
                p = page.evaluate(PROBE)
                now = time.time()
                t0 = t0 or (event_ts(kind, phase, t_launch - 1) if kind else first_reject_ts(a.url, t_launch - 1))
                for name, fn in conds.items():
                    if name not in seen and fn(p):
                        seen[name] = now
                if demo in ("overclaim", "netcut") and not shot_taken and len(seen) == len(conds):
                    page.wait_for_timeout(1500)
                    shots(demo)
                    shot_taken = True
                if len(seen) == len(conds) and done.exists():
                    break
                time.sleep(0.4)
            ref = t0 or t_launch
            say(f"      reference: {('demo event ' + kind + (' ' + phase if phase else '') if kind else 'first packet rejected by the gateway') if t0 else 'launch'} at {time.strftime('%H:%M:%S', time.localtime(ref))}")
            for name in conds:
                if name in seen:
                    say(f"PASS  {name:9} after {seen[name] - ref:5.1f} s")
                else:
                    say(f"FAIL  {name:9} not seen within {time.time() - ref:.0f} s")
            for t in [t for t in page.evaluate(PROBE)["tl"] if t not in base["tl"]][:4]:
                say(f"      timeline: {t}")
            for _ in range(600):
                if done.exists():
                    break
                time.sleep(0.5)
            res = (a.out / f"demo-{demo}.txt").read_text(encoding="utf-8", errors="replace").strip().splitlines()
            say(f"      demo.py {demo}: {res[-1] if res else '?'}")
            page.wait_for_timeout(5000)
        browser.close()
    (a.out / "verify-live.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
