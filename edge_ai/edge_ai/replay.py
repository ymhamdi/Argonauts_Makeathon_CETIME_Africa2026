"""Offline replay of a rig-logger session through ThreeStageState (Stage 1-3).

    windows = load_windows("logs/<session>/values.csv", source="prefer_verified")
    rec = replay(windows)                      # one record per 5 s window
    plot_replay(rec, "replay.png")             # same panels as the synthetic harness

``source``: "verified" (gateway-checked rows only), "raw" (unverified telemetry only) or
"prefer_verified" (per window and machine: verified rows if any, else raw: use this if
the trust layer dropped out during the session).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

from .config import DEFAULT_SITE, Measurement, SiteConfig
from .riglog import read_values
from .state import ThreeStageState

WINDOW_MS = 5000


def _num(s: str) -> Optional[float]:
    if s == "" or s is None:
        return None
    try:
        return float(s)
    except ValueError:
        return None  # e.g. heartbeat "mode": "remote"


def load_windows(values_csv: str | Path, source: str = "prefer_verified") -> list[tuple[float, dict]]:
    """values.csv -> [(t_s, {machine: {variable: value}})], one entry per 5 s window, sorted."""
    if source not in ("verified", "raw", "prefer_verified"):
        raise ValueError(source)
    buckets: dict[int, dict[str, dict[str, dict]]] = {}
    for r in read_values(values_csv):
        if r["kind"] not in ("verified", "telemetry") or r["ts_ms"] == "":
            continue
        stream = "verified" if r["verified"] == "1" else "raw"
        if source != "prefer_verified" and stream != source:
            continue
        b = int(r["ts_ms"]) // WINDOW_MS
        buckets.setdefault(b, {}).setdefault(r["machine"], {}).setdefault(stream, {})[r["variable"]] = _num(r["value"])
    out = []
    for b in sorted(buckets):
        tel = {}
        for machine, streams in buckets[b].items():
            vals = streams.get("verified") if "verified" in streams else streams.get("raw")
            if vals is not None:
                tel[machine] = vals
        out.append(((b + 1) * WINDOW_MS / 1000.0, tel))
    return out


@dataclass
class ReplayRecord:
    t: list = field(default_factory=list)
    x: list = field(default_factory=list)  # KF temperatures
    y: list = field(default_factory=list)  # measured layer temperatures (nan if missing)
    d_cold: list = field(default_factory=list)
    UA_hot: list = field(default_factory=list)
    UA_cold: list = field(default_factory=list)
    COP: list = field(default_factory=list)
    nis: list = field(default_factory=list)
    flow_source: list = field(default_factory=list)
    site: SiteConfig = DEFAULT_SITE

    def arrays(self) -> dict:
        return {k: np.asarray(v) for k, v in self.__dict__.items() if k != "site"}


def replay(windows: Iterable[tuple[float, dict]], site: SiteConfig = DEFAULT_SITE,
           state: Optional[ThreeStageState] = None) -> ReplayRecord:
    st = state or ThreeStageState(site)
    rec = ReplayRecord(site=site)
    for t, tel in windows:
        m = Measurement.from_telemetry(site, tel)
        ks = st.update(m, t)
        if ks is None or not st.kf.initialized:
            continue
        th = st.theta
        rec.t.append(t)
        rec.x.append(st.kf.temps)
        rec.y.append(np.r_[m.T_hot, m.T_cold])
        rec.d_cold.append(st.kf.cold_load)
        rec.UA_hot.append(th.UA_hot)
        rec.UA_cold.append(th.UA_cold)
        rec.COP.append(th.COP)
        rec.nis.append(ks.nis)
        rec.flow_source.append(ks.flow_source)
    return rec


def plot_replay(rec: ReplayRecord, path: str | Path, title: str = "Replay through ThreeStageState",
                truth: Optional[dict] = None) -> None:
    """Panels: state vs measurement per layer, theta convergence, d_cold + flow source.

    ``truth`` (synthetic runs only): {"t": [...], "T": (N, n_temps), "d_cold": [...], "UA_hot", "UA_cold"}.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    a = rec.arrays()
    s = rec.site
    if len(a["t"]) == 0:
        raise ValueError("nothing to plot: no window initialised the filter")
    th = (a["t"] - a["t"][0]) / 3600.0
    names = [v for v in s.tank_hot.node_vars] + [v for v in s.tank_cold.node_vars]
    fig, ax = plt.subplots(4, 1, figsize=(11, 11), sharex=True)
    for i, nm in enumerate(names):
        axi = ax[0] if i < s.n_hot else ax[1]
        line, = axi.plot(th, a["x"][:, i], lw=1, label=f"{nm} KF")
        axi.plot(th, a["y"][:, i], ".", ms=1.5, alpha=0.35, color=line.get_color(), label=f"{nm} measured")
        if truth is not None:
            tt = (np.asarray(truth["t"]) - a["t"][0]) / 3600.0
            axi.plot(tt, np.asarray(truth["T"])[:, i], "--", lw=0.8, color="k", alpha=0.6,
                     label="truth" if i in (0, s.n_hot) else None)
    ax[0].set_ylabel("hot tank (°C)")
    ax[1].set_ylabel("cold tank (°C)")
    ax[2].plot(th, a["UA_hot"], label="UA_hot (RLS)")
    ax[2].plot(th, a["UA_cold"], label="UA_cold (RLS)")
    if truth is not None:
        ax[2].axhline(truth["UA_hot"], color="C0", ls="--", lw=0.8, label="UA_hot true")
        ax[2].axhline(truth["UA_cold"], color="C1", ls="--", lw=0.8, label="UA_cold true")
    ax[2].set_ylabel("W/K")
    ax[2].set_title(f"theta convergence (COP fixed at {a['COP'][-1]:.2f}, assumed)", fontsize=9)
    ax[3].plot(th, a["d_cold"], lw=0.8, label="d_cold (KF)")
    if truth is not None and "d_cold" in truth:
        ax[3].plot((np.asarray(truth["t"]) - a["t"][0]) / 3600.0, truth["d_cold"], "k--", lw=0.8, label="truth")
    est = np.array([f == "duty_estimate" for f in a["flow_source"]])
    if est.any():
        ax[3].fill_between(th, 0, 1, where=est, transform=ax[3].get_xaxis_transform(), color="grey", alpha=0.12,
                           label="flow from pump duty (<1 L/min)")
    ax[3].set_ylabel("W")
    ax[3].set_xlabel("time since first window (h)")
    for x in ax:
        x.legend(fontsize=7, loc="upper right", ncol=2)
        x.grid(alpha=0.3)
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def summary(rec: ReplayRecord) -> dict:
    a = rec.arrays()
    y, x = a["y"], a["x"]
    ok = np.isfinite(y)
    resid = np.where(ok, y - x, np.nan)
    src, n = {}, len(rec.flow_source)
    for f in rec.flow_source:
        src[f] = src.get(f, 0) + 1
    return {
        "windows": int(len(a["t"])),
        "hours": float((a["t"][-1] - a["t"][0]) / 3600) if len(a["t"]) else 0.0,
        "missing_share_per_layer": [round(float(1 - ok[:, i].mean()), 4) for i in range(y.shape[1])],
        "rms_meas_minus_kf": [round(float(np.sqrt(np.nanmean(resid[:, i] ** 2))), 4) for i in range(y.shape[1])],
        "theta_final": {"UA_hot": float(a["UA_hot"][-1]), "UA_cold": float(a["UA_cold"][-1]), "COP": float(a["COP"][-1])},
        "mean_nis": float(np.nanmean(a["nis"])) if np.isfinite(a["nis"]).any() else math.nan,
        "flow_source_share": {k: round(v / n, 4) for k, v in src.items()},
    }
