import os as _os

from .dam_paths import intel as _intel

# On an Intel Mac NumPy is built on OpenBLAS, whose idle thread can spin about one core; OpenBLAS reads
# OPENBLAS_NUM_THREADS when NumPy is first imported, so it is set here. Apple silicon: unchanged.
if _intel():
    _os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
