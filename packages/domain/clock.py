from __future__ import annotations

import math
from typing import Protocol


class SimulationClock(Protocol):
    @property
    def now_s(self) -> float:
        """Current simulation time in seconds."""
        ...

    @property
    def step_s(self) -> float:
        """Fixed simulation step in seconds."""
        ...

    def advance(self) -> float:
        """Advance exactly one step and return the new simulation time."""
        ...


class FixedStepClock:
    """Deterministic simulation clock that never reads wall-clock time."""

    def __init__(self, step_s: float = 1.0, start_s: float = 0.0) -> None:
        if not math.isfinite(step_s) or step_s <= 0.0:
            raise ValueError("step_s must be finite and greater than zero")
        if not math.isfinite(start_s) or start_s < 0.0:
            raise ValueError("start_s must be finite and non-negative")

        self._step_s = step_s
        self._now_s = start_s

    @property
    def now_s(self) -> float:
        return self._now_s

    @property
    def step_s(self) -> float:
        return self._step_s

    def advance(self) -> float:
        self._now_s += self._step_s
        return self._now_s
