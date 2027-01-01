"""Which kind of Mac this is. Standard library only."""
from __future__ import annotations

import os
import platform


def intel() -> bool:
    """An Intel Mac (x86_64), judged from the Python running this (its wheels are the ones pip installs);
    SMART_TRACKER_PLATFORM=intel or apple forces it."""
    force = os.environ.get("SMART_TRACKER_PLATFORM", "")
    if force in ("intel", "apple"):
        return force == "intel"
    return platform.machine() == "x86_64"
