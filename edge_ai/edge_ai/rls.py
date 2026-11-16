"""Recursive least squares with exponential forgetting (Haffouz's Stage 2 core).

Used by ``edge_ai.estimator.RigEstimator`` for the rig parameters it identifies from
verified telemetry (UA_hot, UA_leg, UA_drive and the cold-tank / Peltier terms). The
regressions themselves live in the estimator; this is the generic update.
"""

from __future__ import annotations

import math

import numpy as np


class RLS:
    """theta_k = theta_{k-1} + K (y - phi' theta_{k-1}),  P_k = (P - K phi' P) / lam."""

    def __init__(self, theta0, P0, lam: float, max_trace: float = math.inf):
        self.theta = np.asarray(theta0, float).copy()
        self.P = np.atleast_2d(np.asarray(P0, float)).copy()
        if self.P.shape == (1, 1) and len(self.theta) > 1:
            self.P = np.eye(len(self.theta)) * self.P[0, 0]
        self.lam, self.max_trace = lam, max_trace

    def update(self, phi, y: float) -> tuple[float, float, float]:
        """One sample. Returns (a-priori error, its scale lam + phi' P phi, a-posteriori error)."""
        phi = np.asarray(phi, float)
        e = y - phi @ self.theta
        Pphi = self.P @ phi
        s = self.lam + phi @ Pphi
        K = Pphi / s
        self.theta = self.theta + K * e
        self.P = (self.P - np.outer(K, Pphi)) / self.lam
        self.P = 0.5 * (self.P + self.P.T)
        tr = np.trace(self.P)
        if tr > self.max_trace:  # windup guard when the regressor is not exciting
            self.P *= self.max_trace / tr
        return float(e), float(s), float(y - phi @ self.theta)
