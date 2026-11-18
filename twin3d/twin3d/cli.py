"""twin3d command line.

  twin3d bake   --scenario main               simulate headless (the stack's code) -> build/<id>.timeline.json.gz
  twin3d render --scenario main [--lang en]   render the baked timeline -> media/<id>_<lang>.mp4 (GPU window opens)
  twin3d run    --scenario main               bake + render
  twin3d stills --scenario main --at 6,20     4K stills at those video times -> media/stills/
  twin3d bench                                bake every scenario headless and check its assertions
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import yaml

from . import contract_map, scenarios
from .sources import timeline
from .sources.inprocess import InProcessRun

PKG = Path(__file__).resolve().parents[1]
CFG = PKG / "configs"
log = logging.getLogger("twin3d")


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _cfg(plant: str = "rig") -> dict:
    cfg = yaml.safe_load((CFG / "scene.yaml").read_text(encoding="utf-8"))
    if plant == "factory":
        cfg = _merge(cfg, yaml.safe_load((CFG / "factory" / "scene.yaml").read_text(encoding="utf-8")))
    return cfg


def _setup(name: str):
    """(contract map, scenario, sizing or None, scene config) for a scenario, rig or factory scale."""
    cm = contract_map.load()
    sc = scenarios.load(name, cm)
    sizing = None
    if sc.plant == "factory":
        from . import factory
        path, sizing = factory.build()
        cm = contract_map.load(path)
    return cm, sc, sizing, _cfg(sc.plant)


def _timeline_path(sc_id: str) -> Path:
    return PKG / "build" / f"{sc_id}.timeline.json.gz"


def cmd_bake(a) -> list:
    cm, sc, sizing, _ = _setup(a.scenario)
    log.info("[SIM] scenario %s (%s): %.2f h, seed %d, policy %s", sc.id, sc.plant, sc.hours, sc.seed, sc.policy)
    run = InProcessRun(cm, sc, sizing)
    meta = {"scenario": sc.id, "seed": sc.seed, "t0": sc.t0, "hours": sc.hours, "policy": sc.policy,
            "source": "inprocess"}
    return timeline.bake(run.run(), _timeline_path(sc.id), meta)


def _render(a, stills_at: list[float] | None = None) -> None:

    from .render.director import Director
    from .render.hud import Hud
    from .render.scene import RigScene

    cm, sc, sizing, cfg = _setup(a.scenario)
    path = _timeline_path(sc.id)
    if not path.exists():
        raise SystemExit(f"[RENDER] no baked timeline {path}: run `twin3d bake --scenario {sc.id}` first")
    meta, states = timeline.load(path)
    log.info("[RENDER] %s: %d windows from %s (stack %s%s)", sc.id, len(states), path.name, meta.get("stack_commit", "")[:7],
             ", dirty" if meta.get("dirty") else "")
    rc = cfg["render"]
    scale = (a.still_scale or rc["still_scale"]) if stills_at else 1
    W, H, fps = round(rc["width"] * scale), round(rc["height"] * scale), rc["fps"]
    director = Director(sc.video)
    scene = RigScene(cm, cfg, gui=not a.software)
    hud = Hud(cm, cfg, a.lang, plant=sizing)
    anchors = scene.anchors()
    times = stills_at if stills_at else [k / fps for k in range(int(director.duration * fps))]
    if a.frames:
        times = times[: a.frames]
    first = 0 if stills_at else a.from_frame          # resume a render: frames [from_frame, end) into a part file
    times = times[first:]
    writer = None
    if not stills_at:
        import imageio_ffmpeg
        out = Path(a.out) if a.out else PKG / "media" / f"{sc.id}_{a.lang}{f'_from{first}' if first else ''}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        writer = imageio_ffmpeg.write_frames(str(out), (W, H), fps=fps, codec="libx264", quality=8,
                                             pix_fmt_out="yuv420p", macro_block_size=8)
        writer.send(None)
    t_start, progress = time.perf_counter(), {"done": 0}   # survives an exception: frames already written
    try:
        _frames(a, times, states, director, scene, hud, anchors, rc, W, H, scale, writer, sc, t_start, first, progress)
    except Exception as e:                       # e.g. the PyBullet window was closed: keep what is rendered
        done = progress["done"]
        log.error("[RENDER] stopped at frame %d: %s. The MP4 holds frames %d..%d; resume with "
                  "--from-frame %d, then join the parts (twin3d join)", first + done, e, first, first + done - 1,
                  first + done)
        if writer:
            writer.close()
        raise SystemExit(1) from e
    if writer:
        writer.close()
        log.info("[RENDER] wrote %s (frames %d..%d in %.0f s)", out, first, first + len(times) - 1,
                 time.perf_counter() - t_start)
    scene.close()


def _frames(a, times, states, director, scene, hud, anchors, rc, W, H, scale, writer, sc, t_start, first,
            progress: dict) -> int:
    prev, fps = None, rc["fps"]
    for k, tv in enumerate(times):
        s = timeline.sample(states, director.sim_time(tv))
        dt = 1.0 / fps if prev is None else max(0.0, tv - prev)
        if writer is None:       # a still: let the particles settle into their flow first
            for _ in range(20):
                scene.update(s, 1.0 / fps)
        scene.update(s, dt)
        prev = tv
        eye, target = director.camera(tv)
        rgb, view, proj = scene.render(eye, target, W, H, rc["fov"], rc["supersample"] if scale == 1 else 1.0)
        apx = {n: scene.project(pt, view, proj, W, H) for n, pt in anchors.items()}
        frame = hud.draw(rgb, s, apx, speed=director.speed(tv), show_panels=director.show_panels(tv))
        if writer:
            writer.send(frame.tobytes())
            progress["done"] = k + 1
        else:
            dst = PKG / "media" / "stills" / f"{sc.id}_{a.lang}_{tv:05.1f}s.png"
            dst.parent.mkdir(parents=True, exist_ok=True)
            frame.save(dst)
            log.info("[RENDER] still %s", dst)
        if k % 60 == 0:
            el = time.perf_counter() - t_start
            log.info("[RENDER] frame %d / %d (%.1f FPS)", first + k, first + len(times), (k + 1) / el if el else 0)
    return len(times)


def cmd_join(a) -> int:
    """Concatenate rendered parts without re-encoding (ffmpeg concat demuxer)."""
    import subprocess
    import tempfile

    import imageio_ffmpeg
    parts = [Path(x) for x in a.parts.split(",")]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.writelines(f"file '{p.resolve().as_posix()}'\n" for p in parts)
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0", "-i", f.name, "-c", "copy",
                        a.out], capture_output=True, text=True, check=False)
    log.info("[RENDER] joined %d parts -> %s (%s)", len(parts), a.out, "ok" if r.returncode == 0 else r.stderr[-300:])
    return r.returncode


def cmd_bench(a) -> int:
    names = [p.stem for p in sorted((CFG / "scenarios").glob("*.yaml"))] if not a.scenario else [a.scenario]
    failed = 0
    for name in names:
        cm, sc, sizing, _ = _setup(name)
        if not sc.asserts:
            continue
        states = list(InProcessRun(cm, sc, sizing).run())
        for desc, ok, detail in scenarios.check(states, sc, cm):
            log.info("[BENCH] %s %-14s %s (%s)", "PASS" if ok else "FAIL", sc.id, desc, detail)
            failed += not ok
    log.info("[BENCH] %s", "all assertions pass" if not failed else f"{failed} assertion(s) FAILED")
    return 1 if failed else 0


def cmd_play(a) -> int:
    from .play import Player
    cm, sc, sizing, cfg = _setup(a.scenario)
    speed = a.speed or sc.playback.get("speed", 120)
    log.info("[PLAY] %s (%s): mouse = orbit / zoom / pan in the 3D window; keys there: + / - speed, space pause, q quit",
             sc.id, sc.plant)
    Player(cm, sc, cfg, sizing, a.lang, speed).run_ui()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="twin3d", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("play", "bake", "render", "run", "stills", "bench", "join"))
    ap.add_argument("--scenario", default=None)
    ap.add_argument("--lang", choices=("fr", "en"), default="fr")
    ap.add_argument("--out", default=None)
    ap.add_argument("--frames", type=int, default=0, help="render only the first N frames (checks)")
    ap.add_argument("--at", default="", help="stills: comma-separated video times (s)")
    ap.add_argument("--software", action="store_true", help="software renderer, no window (no transparency)")
    ap.add_argument("--still-scale", type=float, default=0, help="stills: x 1920 x 1080 (default: configs render.still_scale)")
    ap.add_argument("--speed", type=float, default=0, help="play: simulated seconds per wall second (default: scenario)")
    ap.add_argument("--from-frame", type=int, default=0, help="render: resume from this frame (writes a part file)")
    ap.add_argument("--parts", default="", help="join: comma-separated MP4 parts, in order (with --out)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S")
    for noisy in ("cvxpy", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if a.command == "bench":
        return cmd_bench(a)
    if a.command == "join":
        return cmd_join(a)
    if a.command == "play":
        if not a.scenario:
            ap.error("--scenario is required")
        return cmd_play(a)
    if not a.scenario:
        ap.error("--scenario is required")
    if a.command in ("bake", "run"):
        cmd_bake(a)
    if a.command in ("render", "run"):
        _render(a)
    if a.command == "stills":
        _render(a, stills_at=[float(x) for x in a.at.split(",") if x])
    return 0


if __name__ == "__main__":
    sys.exit(main())
