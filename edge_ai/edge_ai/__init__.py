"""ARGONAUTS edge-AI planner for the live stack.

Model: security/tools/rig_model.py (the stack's rig), linearised in ``edge_ai.rig``.
Stage 1-2: ``edge_ai.estimator`` (Kalman filter + RLS). Stage 3: ``edge_ai.gru``
(persistence by default). MPC: ``edge_ai.rig_mpc``. Live service: ``edge_ai.planner``
(NATS). Validation on Mayssam's PlantSim: ``edge_ai.harness``.

Modules are imported on demand (``from edge_ai.rig import RigSpec``): importing the
package itself pulls in nothing heavy.
"""
