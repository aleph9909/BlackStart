"""Pure sampled PID with explicit direction and conditional integration."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from packages.domain.models import require_finite, require_non_negative, require_positive


class ControlDirection(Enum):
    PV_MINUS_SP = 1  # Cooling: warmer water requires greater output.
    SP_MINUS_PV = -1


@dataclass(frozen=True)
class PIDConfig:
    kp: float = 0.3
    ki: float = 0.003
    kd: float = 0.0
    sample_time_s: float = 1.0
    output_min: float = 0.0
    output_max: float = 1.0
    bias: float = 0.6
    direction: ControlDirection = ControlDirection.PV_MINUS_SP

    def __post_init__(self) -> None:
        for name in ("kp", "ki", "kd"):
            require_non_negative(name, getattr(self, name))
        require_positive("sample_time_s", self.sample_time_s)
        for name in ("output_min", "output_max", "bias"):
            require_finite(name, getattr(self, name))
        if not self.output_min < self.output_max:
            raise ValueError("output_min must be less than output_max")
        if not self.output_min <= self.bias <= self.output_max:
            raise ValueError("bias must lie inside output bounds")
        if not isinstance(self.direction, ControlDirection):
            raise TypeError("direction must be a ControlDirection")


@dataclass(frozen=True)
class PIDState:
    integral: float = 0.0
    previous_pv: float | None = None

    def __post_init__(self) -> None:
        require_finite("integral", self.integral)
        if self.previous_pv is not None:
            require_finite("previous_pv", self.previous_pv)


@dataclass(frozen=True)
class PIDObservation:
    setpoint: float
    process_variable: float
    error: float
    p_term: float
    i_term: float
    d_term: float
    unsaturated_output: float
    output: float
    saturation: str
    tracking: bool


class PIDController:
    def __init__(self, config: PIDConfig | None = None) -> None:
        self.config = config or PIDConfig()

    def reset(self) -> PIDState:
        return PIDState()

    def step(
        self,
        state: PIDState,
        setpoint: float,
        pv: float,
        *,
        dt_s: float,
        track_output: float | None = None,
    ) -> tuple[PIDState, PIDObservation]:
        cfg = self.config
        require_positive("dt_s", dt_s)
        if dt_s != cfg.sample_time_s:
            raise ValueError("dt_s must exactly match PID sample_time_s")
        require_finite("setpoint", setpoint)
        require_finite("pv", pv)
        direction = cfg.direction.value
        error = direction * (pv - setpoint)
        p = cfg.kp * error
        # Derivative on measurement avoids a setpoint derivative kick.
        d = (
            0.0
            if state.previous_pv is None
            else (cfg.kd * direction * (pv - state.previous_pv) / dt_s)
        )
        if track_output is not None:
            require_finite("track_output", track_output)
            if not cfg.output_min <= track_output <= cfg.output_max:
                raise ValueError("track_output must lie inside output bounds")
            integral = track_output - cfg.bias - p - d
        else:
            increment = cfg.ki * error * dt_s
            candidate = cfg.bias + p + state.integral + increment + d
            # Reject only increments pushing farther into saturation; unwind is allowed.
            blocked = (candidate > cfg.output_max and increment > 0) or (
                candidate < cfg.output_min and increment < 0
            )
            integral = state.integral if blocked else state.integral + increment
        raw = cfg.bias + p + integral + d
        require_finite("PID output", raw)
        output = min(cfg.output_max, max(cfg.output_min, raw))
        saturation = "HIGH" if raw > cfg.output_max else "LOW" if raw < cfg.output_min else "NONE"
        return PIDState(integral, pv), PIDObservation(
            setpoint,
            pv,
            error,
            p,
            integral,
            d,
            raw,
            output,
            saturation,
            track_output is not None,
        )
