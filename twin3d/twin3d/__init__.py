"""ARGONAUTS 3D digital twin: renders the stack's own plant model, planner and proof chain.
The engine adds no physics: every number comes from the stack's code, imported."""

import os

# Two OpenBLAS copies get loaded (numpy's, and scs's through cvxpy), each reserving buffers for every CPU
# thread. Under memory pressure (18 Nov: OneDrive syncing the venvs, 1.5 GB free) that reservation fails
# and OpenBLAS ends the process silently with exit code 1. The twin needs no 20-thread BLAS: cap it, before
# numpy is imported. An explicit setting in the environment still wins.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")

__version__ = "0.1.0"
