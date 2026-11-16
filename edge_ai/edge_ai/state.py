"""ThreeStageState: s_t = [x_t (Kalman), theta_t (RLS), h_t (forecaster)] and the MPC hand-off.

    st = ThreeStageState(site, forecaster=gru)          # or forecaster=None -> persistence
    for t, telemetry in stream:                          # 5 s telemetry, contract names
        st.update(telemetry, t)
        if due_every_15_min:
            res = mpc.solve(st.mpc_inputs(price=price_next_6h))
            publish(res.setpoints(site))

Stage 1 runs on every sample. Stage 2 is fed every sample but only updates once per
``RLSConfig.window_s``. Stage 3 sees Stage-1 states averaged over ``forecast_step_s``.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Mapping, Optional, Union

import numpy as np

from .config import DEFAULT_SITE, KalmanConfig, Measurement, RLSConfig, SiteConfig, Telemetry, ThetaPrior
from .gru import Forecaster, PersistenceForecaster
from .kalman import KalmanStep, TankKalmanFilter
from .mpc import MPCInputs
from .rls import RLSUpdate, ThermalParamEstimator
from .thermal import Theta, drive_heat, loop_conductance


@dataclass
class StateSnapshot:
    t: float
    x: np.ndarray  # temperatures (n_temps,)
    x_full: np.ndarray  # KF state incl. d_cold
    P: np.ndarray
    d_cold: float  # W, estimated unmodelled cold-tank gain (pump_2 branch); nan if disabled
    theta: Theta
    theta_by_asset: dict
    kalman: Optional[KalmanStep]  # innovation, NIS -> future plausibility checks
    rls: dict[str, RLSUpdate]  # last a-priori residuals per regression
    forecast: Optional[np.ndarray] = None  # (H, n_state) at forecast_step_s spacing
    forecast_hidden: Optional[np.ndarray] = None  # GRU h_t when available


class ThreeStageState:
    def __init__(self, site: SiteConfig = DEFAULT_SITE, prior: Optional[ThetaPrior] = None,
                 kf_cfg: KalmanConfig = KalmanConfig(), rls_cfg: RLSConfig = RLSConfig(),
                 forecaster: Optional[Forecaster] = None, forecast_step_s: Optional[float] = None,
                 forecast_horizon: int = 24, adapt_kf_theta: bool = True, history_len: int = 256):
        self.site = site
        self.prior = prior or ThetaPrior.from_site(site)
        self.rls = ThermalParamEstimator(site, self.prior, rls_cfg)
        self.kf = TankKalmanFilter(site, self.rls.theta, kf_cfg)
        forecast_step_s = forecast_step_s or site.decision_period_s
        self.forecaster: Forecaster = forecaster or PersistenceForecaster(forecast_step_s, forecast_horizon)
        if abs(self.forecaster.step_s - forecast_step_s) > 1e-9:
            raise ValueError("forecaster.step_s must equal forecast_step_s")
        self.forecast_step_s = forecast_step_s
        self.adapt_kf_theta = adapt_kf_theta
        self.history: deque[tuple[float, np.ndarray]] = deque(maxlen=max(history_len, self.forecaster.lookback))
        self._acc: Optional[list] = None  # [t_start, sum_x, n]
        self.t: float = math.nan
        self.last_meas: Optional[Measurement] = None
        self.last_kf: Optional[KalmanStep] = None
        self._forecast_cache: Optional[tuple[float, np.ndarray]] = None

    @property
    def n_state(self) -> int:
        return self.kf.n

    # ------------------------------------------------------------------ ingest
    def update(self, data: Union[Measurement, Telemetry], t: float) -> Optional[KalmanStep]:
        """Ingest one sample at unix time ``t`` (s). Non-increasing ``t`` is ignored."""
        m = data if isinstance(data, Measurement) else Measurement.from_telemetry(self.site, data)
        if not math.isnan(self.t) and t <= self.t:
            return None
        if not self.kf.initialized:
            ks = self.kf.step(m, 0.0)  # dt = 0: initialise from the first measurement
        else:
            ks = self.kf.step(m, t - self.t)
        self.t, self.last_meas, self.last_kf = t, m, ks
        if not self.kf.initialized:
            return ks
        self.rls.update(t, self.kf.temps, m)
        if self.adapt_kf_theta:
            self.kf.set_theta(self.rls.theta)
        self._accumulate(t, self.kf.x)
        return ks

    def _accumulate(self, t: float, x: np.ndarray) -> None:
        if self._acc is None:
            self._acc = [t, np.zeros_like(x), 0]
        self._acc[1] += x
        self._acc[2] += 1
        if t - self._acc[0] >= self.forecast_step_s:
            self.history.append((t, self._acc[1] / self._acc[2]))
            self._acc = None
            self._forecast_cache = None

    # ------------------------------------------------------------------ outputs
    @property
    def theta(self) -> Theta:
        return self.rls.theta

    def forecast(self) -> Optional[np.ndarray]:
        """Stage-3 forecast (H, n_state) from the decimated history; cached per new sample."""
        if not self.history:
            return None
        t_last = self.history[-1][0]
        if self._forecast_cache and self._forecast_cache[0] == t_last:
            return self._forecast_cache[1]
        X = np.array([x for _, x in self.history])
        f = self.forecaster.predict(X, t_last)
        self._forecast_cache = (t_last, f)
        return f

    def snapshot(self, with_forecast: bool = True) -> StateSnapshot:
        f = self.forecast() if with_forecast else None
        return StateSnapshot(
            t=self.t, x=self.kf.temps, x_full=self.kf.x.copy(), P=self.kf.P.copy(), d_cold=self.kf.cold_load,
            theta=self.theta, theta_by_asset=self.rls.theta_by_asset(), kalman=self.last_kf,
            rls=dict(self.rls.last), forecast=f, forecast_hidden=getattr(self.forecaster, "last_hidden", None),
        )

    def mpc_inputs(self, price, horizon: Optional[int] = None, dt: Optional[float] = None,
                   T_amb_hot=None, T_amb_cold=None, d_hot=0.0, prev_P_heater: float = 0.0,
                   prev_Q_drive: float = 0.0, chiller_schedule=None) -> MPCInputs:
        """Everything the MPC needs from x_t, theta_t, h_t.

        * d_cold over the horizon comes from the Stage-3 forecast of the KF's d state
          (re-sampled to the MPC step); without one, the current estimate is held.
        * T_amb defaults to the last measurement held flat (pass a weather forecast to override).
        * Q_drive_max: what the drive exchanger can take at full pump_1 flow from the current
          top-layer temperature (UA_drive prior; not in the contract).
        """
        price = np.asarray(price, float)
        H = horizon or len(price)
        dt = dt or self.forecast_step_s
        m = self.last_meas
        T_amb_hot = T_amb_hot if T_amb_hot is not None else self._held("T_amb_hot")
        T_amb_cold = T_amb_cold if T_amb_cold is not None else self._held("T_amb_cold")
        d = self.kf.cold_load
        if self.kf.has_d:
            f = self.forecast()
            if f is not None:
                tf = self.forecast_step_s * (1 + np.arange(len(f)))
                tm = dt * np.arange(H)  # d over step k ~ value at its start
                d = np.interp(tm, np.r_[0.0, tf], np.r_[self.kf.cold_load, f[:, -1]])
        else:
            d = 0.0
        s = self.site
        T_cold_side = float(np.asarray(T_amb_cold, float).ravel()[0])
        q_max = drive_heat(loop_conductance(s.pump_1.flow_max_lpm), float(self.kf.temps[0]) + s.chiller.T_drive_offset,
                           T_cold_side, s.chiller.UA_drive_prior)
        return MPCInputs(
            T0=self.kf.temps, theta=self.theta, price=price[:H], T_amb_hot=T_amb_hot, T_amb_cold=T_amb_cold,
            d_cold=d, d_hot=d_hot, cutoff_tripped=None if m is None else m.cutoff_tripped,
            T_drive_meas=math.nan if m is None else m.T_drive,
            flow_meas_lpm=self._held("flow_1"), Q_drive_max=q_max, chiller_schedule=chiller_schedule,
            prev_P_heater=prev_P_heater, prev_Q_drive=prev_Q_drive,
        )

    def _held(self, name: str) -> float:
        return self.kf._last_inputs.get(name, self.kf.cfg.T_amb_fallback if name.startswith("T_amb") else 0.0)

    # ------------------------------------------------------------------ checkpoint
    def checkpoint(self) -> dict:
        """JSON-serialisable s_t (for the 15-min flash / Neo4j checkpoint). GRU weights are not included."""
        return {
            "v": 1, "t": self.t,
            "kf": {"x": self.kf.x.tolist(), "P": self.kf.P.tolist(), "inputs": dict(self.kf._last_inputs)},
            "rls": {"hot": {"theta": self.rls.hot.theta.tolist(), "P": self.rls.hot.P.tolist()},
                    "cold": {"theta": self.rls.cold.theta.tolist(), "P": self.rls.cold.P.tolist()}},
            "history": [[t, x.tolist()] for t, x in self.history],
        }

    def restore(self, ck: Mapping) -> None:
        self.t = float(ck["t"])
        self.kf.x = np.array(ck["kf"]["x"], float)
        self.kf.P = np.array(ck["kf"]["P"], float)
        self.kf._last_inputs = dict(ck["kf"]["inputs"])
        self.kf.initialized = True
        for k in ("hot", "cold"):
            est = getattr(self.rls, k)
            est.theta = np.array(ck["rls"][k]["theta"], float)
            est.P = np.array(ck["rls"][k]["P"], float)
        self.history.clear()
        self.history.extend((float(t), np.array(x, float)) for t, x in ck["history"])
        self.kf.set_theta(self.rls.theta)
        self._forecast_cache = None
