"""One immutable telemetry snapshot and atomic external requests, no physical writer."""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from threading import RLock
from types import MappingProxyType

from packages.control.models import ControlMode, PlantControlOutput, PlantControlRequest
from packages.domain import ChillerCommand, PumpCommand, SimulationSample
from packages.protocols.tags import TAGS, Access, Quality, Scalar, TagValue, Timing

# Only existing temperature instruments may pass through the reporting boundary.
TEMPERATURE_MEASUREMENTS = frozenset(("plant.chws.temperature", "plant.chwr.temperature"))
TemperatureMeasurement = Callable[[str, float, float], float | None]


WRITABLE_REQUESTS = frozenset(name for name, tag in TAGS.items() if tag.access == Access.READ_WRITE)


@dataclass(frozen=True)
class PendingRequestState:
    request: PlantControlRequest
    accepted_at_s: tuple[tuple[str, float], ...]
    boundary_s: float

    def __post_init__(self) -> None:
        names = tuple(name for name, _ in self.accepted_at_s)
        if len(names) != len(WRITABLE_REQUESTS) or set(names) != WRITABLE_REQUESTS:
            raise ValueError("checkpoint must include each writable request timestamp")
        if (
            not math.isfinite(self.boundary_s)
            or self.boundary_s < 0
            or any(
                not math.isfinite(at) or not 0 <= at <= self.boundary_s
                for _, at in self.accepted_at_s
            )
        ):
            raise ValueError("invalid request checkpoint timestamp")
        if not 277.15 <= self.request.setpoint_k <= 293.15:
            raise ValueError("pending setpoint is outside the protocol range")


class RequestConflict(RuntimeError):
    """The request changed after a trusted supervisory preflight."""


class ProtocolRuntime:
    """Synchronous critical sections never await; both adapters share this bridge.

    publish receives the two components of ControlledSample without importing services.
    Request writes replace one immutable object; multi-value writes are all-or-nothing.
    Reset is consumed once by take_request. No method can write physics/control state.
    """

    def __init__(
        self,
        measurement: TemperatureMeasurement | None = None,
        *,
        pending: PendingRequestState | None = None,
    ) -> None:
        self._revision = 0
        self._measurement = measurement
        self._lock = RLock()
        self._request = PlantControlRequest() if pending is None else pending.request
        self._time_s = 0.0 if pending is None else pending.boundary_s
        self._values: Mapping[str, TagValue] = MappingProxyType(
            {name: TagValue(None, 0, Quality.UNAVAILABLE) for name in TAGS}
        )
        self._request_times = (
            dict.fromkeys(WRITABLE_REQUESTS, 0.0)
            if pending is None
            else dict(pending.accepted_at_s)
        )

    @property
    def has_measurement_projection(self) -> bool:
        return self._measurement is not None

    def export_pending(self) -> PendingRequestState:
        """Read pending intent atomically, without consuming the reset pulse."""
        with self._lock:
            return PendingRequestState(
                self._request, tuple(sorted(self._request_times.items())), self._time_s
            )

    def request_revision(self) -> int:
        with self._lock:
            return self._revision

    def take_request(self) -> PlantControlRequest:
        with self._lock:
            request = self._request
            self._request = replace(request, reset=False)
            return request

    def write(self, changes: Mapping[str, object], *, expected_revision: int | None = None) -> None:
        with self._lock:
            if expected_revision is not None and expected_revision != self._revision:
                raise RequestConflict("pending request changed")
            candidate = self._request
            for name, value in changes.items():
                if name not in TAGS:
                    raise KeyError(name)
                if TAGS[name].access != Access.READ_WRITE:
                    raise PermissionError(f"read-only: {name}")
                if name in ("request.run", "request.reset"):
                    if type(value) is not bool:
                        raise TypeError("Boolean required")
                    candidate = (
                        replace(candidate, run=value)
                        if name == "request.run"
                        else replace(candidate, reset=value)
                    )
                elif name == "request.mode":
                    if not isinstance(value, str):
                        raise TypeError("AUTO/MANUAL String required")
                    candidate = replace(candidate, mode=ControlMode(value))
                else:
                    if type(value) is not float:
                        raise TypeError("Double required")
                    if not math.isfinite(value):
                        raise ValueError("finite value required")
                    if name == "control.chws.setpoint":
                        if not 4 <= value <= 20:
                            raise ValueError("setpoint must be 4-20 °C")
                        candidate = replace(candidate, setpoint_k=value + 273.15)
                    else:
                        if not 0 <= value <= 100:
                            raise ValueError("manual request must be 0-100 %")
                        if name == "pump.p101.manual_request":
                            candidate = replace(candidate, manual_pump=PumpCommand(value / 100))
                        else:
                            candidate = replace(
                                candidate, manual_chiller=ChillerCommand(value / 100)
                            )
            self._request = candidate
            self._request_times.update(dict.fromkeys(changes, self._time_s))
            if changes:
                self._revision += 1

    def snapshot(self) -> Mapping[str, TagValue]:
        with self._lock:
            r = self._request
            requests: dict[str, Scalar] = {
                "request.run": r.run,
                "request.reset": r.reset,
                "request.mode": r.mode.value,
                "control.chws.setpoint": r.setpoint_k - 273.15,
                "pump.p101.manual_request": r.manual_pump.value * 100.0,
                "chiller.ch01.manual_request": r.manual_chiller.value * 100.0,
            }
            return MappingProxyType(
                {
                    **self._values,
                    **{
                        name: TagValue(value, self._request_times[name], Quality.GOOD)
                        for name, value in requests.items()
                    },
                }
            )

    def publish(self, physical: SimulationSample, control: PlantControlOutput) -> None:
        """Project a completed controlled interval; temperatures retain end timestamps.

        Algebraic observations and control results use interval start. They describe
        the interval that just completed, not a recomputation using the end state.
        """
        t, c = physical.transition, control
        p, ch = t.observations.pump, t.observations.chiller
        raw: dict[str, Scalar | None] = {
            "system.simulation_time": physical.end_time_s,
            "plant.chws.temperature": t.next_state.supply_temperature_k - 273.15,
            "plant.chwr.temperature": t.next_state.return_temperature_k - 273.15,
            "plant.heat_load": t.inputs.heat_load_w / 1000,
            "pump.p101.command": c.inputs.pump_command.value * 100.0,
            "pump.p101.flow": p.water_flow_kg_s,
            "pump.p101.head": p.head_m,
            "pump.p101.differential_pressure": p.differential_pressure_pa / 1000,
            "pump.p101.state": c.state.pump.state.value,
            "pump.p101.owner": c.pump_owner,
            "pump.p101.run_requested": c.pump_run_requested,
            "chiller.ch01.command": c.inputs.chiller_command.value * 100.0,
            "chiller.ch01.requested_cooling": ch.requested_cooling_power_w / 1000,
            "chiller.ch01.actual_cooling": ch.cooling_power_w / 1000,
            "chiller.ch01.leaving_temperature": (
                None if ch.leaving_temperature_k is None else ch.leaving_temperature_k - 273.15
            ),
            "chiller.ch01.state": c.state.chiller.state.value,
            "chiller.ch01.owner": c.chiller_owner,
            "chiller.ch01.run_requested": c.chiller_run_requested,
            "control.chws.process_variable": c.pid.process_variable - 273.15,
            "control.chws.applied_setpoint": c.pid.setpoint - 273.15,
            "control.chws.error": c.pid.error,
            "control.chws.output": c.pid.output * 100.0,
            "control.chws.p_term": c.pid.p_term * 100.0,
            "control.chws.i_term": c.pid.i_term * 100.0,
            "control.chws.d_term": c.pid.d_term * 100.0,
            "control.chws.mode": c.state.mode.value,
            "permissive.chiller.pump_running": c.permissives.pump_running,
            "permissive.chiller.minimum_flow": c.permissives.minimum_flow,
            "permissive.chiller.no_hard_trip": c.permissives.no_hard_trip,
            "interlock.chiller.loss_of_flow": c.interlocks.loss_of_flow,
            "interlock.chiller.pump_unavailable": c.interlocks.pump_unavailable,
            "alarm.chws_high": c.state.high_alarm.active,
            "alarm.chws_low": c.state.low_alarm.active,
            "alarm.loss_of_flow": c.state.flow_alarm.active,
            "alarm.chiller_tripped": c.state.trip_alarm.active,
        }
        if self._measurement is not None:
            for name in sorted(TEMPERATURE_MEASUREMENTS):
                value = raw[name]
                assert isinstance(value, float)
                reported = self._measurement(name, value, physical.start_time_s)
                if reported is not None and not math.isfinite(reported):
                    raise ValueError(f"nonfinite temperature measurement: {name}")
                raw[name] = reported
        with self._lock:
            self._time_s = physical.end_time_s
            self._values = MappingProxyType(
                {
                    name: TagValue(
                        value,
                        physical.end_time_s
                        if TAGS[name].timing == Timing.END
                        else physical.start_time_s,
                        Quality.UNAVAILABLE if value is None else Quality.GOOD,
                    )
                    for name, value in raw.items()
                }
            )
