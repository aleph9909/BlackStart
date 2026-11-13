"""Read only the local owner's most recent completed scan and its pending intent."""

import math
from collections import deque
from dataclasses import asdict, replace
from typing import cast
from uuid import UUID

from packages.operations.policy import Limits, State
from packages.protocols.tags import TAGS, Quality, Timing
from services.simulator.controlled import ControlledSample
from services.simulator.scan import ControlledScan

SUPPLY = "plant.chws.temperature"
APPLIED = "control.chws.applied_setpoint"
SETPOINT = "control.chws.setpoint"
FLOW = "pump.p101.flow"
REQUIRED = (SUPPLY, APPLIED, SETPOINT, FLOW, "system.simulation_time")


class ScanObserver:
    def __init__(self, simulation: ControlledScan, instance: UUID, limits: Limits) -> None:
        self.simulation = simulation
        self.instance = str(instance)
        self.limits = limits
        self.sample: ControlledSample | None = None
        self.sampled = 0.0
        self.scan = 0
        self.epoch = 0
        self.context: tuple[object, ...] | None = None
        self.temperatures: deque[float] = deque(maxlen=limits.stable_scans)

    def observe(self, sample: ControlledSample, monotonic: float) -> State | None:
        completed = self.simulation.completed_scans
        if completed != self.scan + 1:
            self.temperatures.clear()
            self.epoch += 1
        self.scan = completed
        self.sample = sample
        self.sampled = monotonic
        state = self.current()
        if state is None:
            self.temperatures.clear()
            self.epoch += 1
            return None
        if state.context != self.context:
            self.epoch += 1
            self.temperatures.clear()
            self.context = state.context
        self.temperatures.append(state.supply_c)
        return replace(state, context_epoch=self.epoch, stable=self._stable(state.applied_c))

    def _stable(self, setpoint: float) -> bool:
        return (
            len(self.temperatures) == self.limits.stable_scans
            and max(self.temperatures) - min(self.temperatures) <= self.limits.stable_span_c
            and all(abs(t - setpoint) <= self.limits.stable_error_c for t in self.temperatures)
        )

    def current(self) -> State | None:
        sample = self.sample
        if sample is None or self.scan != self.simulation.completed_scans:
            return None
        runtime = self.simulation.runtime
        revision = runtime.request_revision()
        request = runtime.export_pending()
        tags = runtime.snapshot()
        if revision != runtime.request_revision():
            return None
        physical, control = sample.physical, sample.control
        if (
            request.boundary_s != physical.end_time_s
            or self.simulation.clock.now_s != physical.end_time_s
            or self.simulation.control_state != control.state
            or self.simulation.physical != physical.transition.next_state
        ):
            return None
        for name in REQUIRED:
            tag = tags[name]
            timestamp = (
                physical.end_time_s if TAGS[name].timing is Timing.END else physical.start_time_s
            )
            if (
                tag.quality is not Quality.GOOD
                or type(tag.value) is not float
                or not math.isfinite(tag.value)
                or (name != SETPOINT and tag.simulation_time_s != timestamp)
            ):
                return None
        supply = physical.transition.next_state.supply_temperature_k - 273.15
        applied = control.pid.setpoint - 273.15
        pending = request.request.setpoint_k - 273.15
        flow = physical.transition.observations.pump.water_flow_kg_s
        if (supply, applied, pending, flow, physical.end_time_s) != tuple(
            tags[name].value for name in REQUIRED
        ):
            return None
        return State(
            self.instance,
            self.scan,
            physical.end_time_s,
            self.sampled,
            revision,
            self.epoch,
            control.state.mode.value,
            request.request.mode.value,
            control.request.run,
            request.request.run,
            request.request.reset,
            control.state.pump.state.value,
            control.state.chiller.state.value,
            applied,
            pending,
            supply,
            flow,
            control.inputs.pump_command.value,
            control.inputs.chiller_command.value,
            control.pump_owner,
            control.chiller_owner,
            control.permissives.pump_running,
            control.permissives.minimum_flow,
            control.permissives.no_hard_trip,
            control.interlocks.loss_of_flow,
            control.interlocks.pump_unavailable,
            any(alarm.condition or alarm.active for alarm in control.alarms[:2]),
            any(alarm.condition or alarm.active for alarm in control.alarms[2:]),
            self._stable(applied),
        )


def reference(state: State | None) -> dict[str, object] | None:
    if state is None:
        return None
    return {**cast(dict[str, object], asdict(state)), "fingerprint": state.fingerprint}
