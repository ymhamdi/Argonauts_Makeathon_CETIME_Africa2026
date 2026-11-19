"""SceneState: everything the renderer may read, one per 5 s window. Sources write it, the renderer
reads it; nothing else crosses that seam. Plain data (JSON-serialisable) so a baked timeline is just
a list of these."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class PlanView:
    """The MPC's last decision (edge_ai Decision / Plan), or the fixed plan."""
    plan_id: str
    t: float
    duties: dict[str, float]                      # step 0, sent to the keeper
    solve_time_s: float
    horizon_step_s: float
    T_pred: list[list[float]] | None = None    # states x (H + 1): hot layers top -> bottom, then T_cold
    T_drive_pred: list[float] | None = None    # edge_ai.rig.loop_coeffs applied to T_pred (the MPC's own law)
    rules: dict[str, bool] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    forecaster: str = "persistence"
    policy: str = "mpc"


@dataclass
class ProofView:
    """In-process: envelopes really signed (argosec.envelope, ephemeral dev keys) and verified; the
    Merkle root of each period is computed with argosec.merkle. Local, NOT anchored on Hedera."""
    packets_ok: int = 0
    packets_rejected: int = 0
    last_reject: dict[str, Any] | None = None
    period_start: float = 0.0
    period_leaves: int = 0
    last_root: str | None = None
    last_root_period: float | None = None
    tampered: bool = False
    anchored: bool = False                        # True only in live mode (Hedera)


@dataclass
class SceneState:
    t: float                                      # unix s, end of the 5 s window
    t_rel: float                                  # s since the run started
    values: dict[str, dict[str, Any]]             # signed window values per machine (what each ESP32 signs)
    truth: dict[str, Any]                         # rig_model internals (label: model), for visuals only
    twin_truth: dict[str, Any]                    # the twin rig's internals (site3, simulated)
    duties: dict[str, float]                      # applied duties (after the STM32 interlocks)
    modes: dict[str, str]                         # board -> STM32 control mode
    interlocks: dict[str, dict[str, bool]]        # board -> {heater_inhibit, chiller_inhibit, ksd301_open}
    keeper: dict[str, Any]                        # Agir: requests, keep-alive, TTL left per board
    plan: PlanView | None
    cusum: dict[str, dict[str, float]]            # "twin|var" -> {S, h, residual}
    alerts: list[dict[str, Any]]                  # alerts raised / cleared in this window
    active_alerts: list[str]
    proof: ProofView
    energy_Wh: dict[str, float]                   # PlantSim.energy integrals, Wh
    events: list[str]                             # scenario events active in this window (ids)
    caption: dict[str, str] | None = None      # {"fr":..., "en":...}

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> SceneState:
        d = dict(d)
        d["plan"] = PlanView(**d["plan"]) if d.get("plan") else None
        d["proof"] = ProofView(**d["proof"])
        return cls(**d)
