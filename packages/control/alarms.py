"""Small deterministic alarm engine, independent of hard interlock authority."""

from dataclasses import dataclass

from packages.domain.models import require_finite, require_non_negative, require_positive


@dataclass(frozen=True)
class AlarmState:
    identity: str
    condition: bool = False
    active: bool = False
    pending_s: float = 0.0


def update_alarm(state: AlarmState, condition: bool, delay_s: float, dt_s: float) -> AlarmState:
    require_non_negative("delay_s", delay_s)
    require_positive("dt_s", dt_s)
    pending = state.pending_s + dt_s if condition else 0.0
    return AlarmState(state.identity, condition, condition and pending >= delay_s, pending)


def temperature_alarm(
    state: AlarmState,
    pv_k: float,
    *,
    threshold_k: float,
    hysteresis_k: float,
    high: bool,
    delay_s: float,
    dt_s: float,
    enabled: bool = True,
) -> AlarmState:
    require_finite("pv_k", pv_k)
    require_positive("threshold_k", threshold_k)
    require_non_negative("hysteresis_k", hysteresis_k)
    # Hysteresis applies to the condition, including while debounce is pending.
    if high:
        condition = pv_k > threshold_k - (hysteresis_k if state.condition else 0)
    else:
        condition = pv_k < threshold_k + (hysteresis_k if state.condition else 0)
    return update_alarm(state, enabled and condition, delay_s, dt_s)
