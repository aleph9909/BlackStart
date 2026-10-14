"""Explicit interval-boundary equipment transitions; timers use simulated seconds."""

from dataclasses import dataclass
from enum import Enum

from packages.domain.models import require_non_negative, require_positive


class EquipmentState(Enum):
    OFF = "OFF"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    FAULTED = "FAULTED"


@dataclass(frozen=True)
class EquipmentStatus:
    state: EquipmentState = EquipmentState.OFF
    elapsed_s: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.state, EquipmentState):
            raise TypeError("state must be an EquipmentState")
        require_non_negative("elapsed_s", self.elapsed_s)


def advance_equipment(
    status: EquipmentStatus,
    *,
    run: bool,
    permitted: bool,
    trip: bool,
    reset: bool,
    start_delay_s: float,
    stop_delay_s: float,
    dt_s: float,
) -> EquipmentStatus:
    """Choose this interval's state, then credit its held duration for the next call.

    OFF always visits STARTING, even with zero delay. Trips dominate reset/run.
    FAULTED resets only with a stopped request; restarting needs a later START.
    """
    require_positive("dt_s", dt_s)
    require_non_negative("start_delay_s", start_delay_s)
    require_non_negative("stop_delay_s", stop_delay_s)
    old = status.state
    new = old
    if trip:
        new = EquipmentState.FAULTED
    elif old == EquipmentState.FAULTED:
        if reset and not run:
            new = EquipmentState.OFF
    elif old == EquipmentState.OFF:
        if run and permitted:
            new = EquipmentState.STARTING
    elif old == EquipmentState.STARTING:
        if not run or not permitted:
            new = EquipmentState.STOPPING
        elif status.elapsed_s >= start_delay_s:
            new = EquipmentState.RUNNING
    elif old == EquipmentState.RUNNING:
        if not run or not permitted:
            new = EquipmentState.STOPPING
    elif old == EquipmentState.STOPPING and status.elapsed_s >= stop_delay_s:
        new = EquipmentState.OFF
    return EquipmentStatus(new, dt_s if new != old else status.elapsed_s + dt_s)
