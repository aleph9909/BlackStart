"""Fixed-step fault execution over the ordinary industrial simulation."""

import random
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from packages.physics import ChilledWaterPlant, PlantConfig
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TagValue
from services.fault_lab.scenario import Category, Fault, FaultType, Scenario
from services.simulator.controlled import ControlledSample
from services.simulator.scan import ControlledScan, ScanState, validate_timestep


class EventType(StrEnum):
    SCHEDULED = "SCHEDULED"
    ACTIVE = "ACTIVE"
    CLEARED = "CLEARED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class Event:
    experiment_run_id: str
    scenario_id: str
    fault_id: str
    fault_category: Category
    fault_type: FaultType
    target: str
    event_type: EventType
    scheduled_time_s: float
    actual_simulation_time_s: float | None
    actual_wall_timestamp: str | None
    actual_wall_elapsed_s: float | None
    parameters: dict[str, float]
    outcome: str


@dataclass(frozen=True)
class Scan:
    sample: ControlledSample
    temperatures: dict[str, TagValue]


@dataclass(frozen=True)
class FaultState:
    """Continuation data for deterministic physical faults and operator pulses."""

    scenario_id: str
    seed: int
    baseline: PlantConfig
    active: tuple[Fault, ...]
    pending: tuple[Fault, ...]


class Experiment:
    def __init__(
        self,
        scenario: Scenario,
        seed: int,
        *,
        state: ScanState | None = None,
        faults: FaultState | None = None,
    ) -> None:
        if (state is None) != (faults is None):
            raise ValueError("restore requires both scan and fault state")
        self.scenario = scenario
        self.seed = seed
        self.run_id = str(uuid4())
        self.source_run_id: str | None = None
        self.events: list[Event] = []
        self.scans: list[Scan] = []
        self.observations: list[dict[str, object]] = []
        self.infrastructure_results: dict[str, tuple[bool, str]] = {}
        self.active = {} if faults is None else {f.fault_id: f for f in faults.active}
        self._last_reported: dict[str, float] = {}
        self._frozen: dict[str, float] = {}
        self._random = {
            f.fault_id: random.Random(f.seed if f.seed is not None else f"{seed}:{f.fault_id}")
            for f in scenario.faults
            if f.kind == FaultType.SENSOR_NOISE
        }
        self._elapsed = 0.0
        self.runtime = ProtocolRuntime(
            self._measure, pending=None if state is None else state.pending
        )
        self.sim = (
            ControlledScan(self.runtime, scenario.config)
            if state is None
            else ControlledScan(self.runtime, state=state)
        )
        self._baseline = self.sim.plant if faults is None else ChilledWaterPlant(faults.baseline)
        self._plants: dict[tuple[Fault, ...], ChilledWaterPlant] = {(): self._baseline}
        self._pending = (
            tuple(f for f in scenario.faults if f.category != Category.COMMUNICATION)
            if faults is None
            else faults.pending
        )
        if faults is not None:
            validate_timestep(self._baseline, self.sim.config.dt_s)
            if self._physical_conditions()[0].config != self.sim.plant.config:
                raise ValueError("effective plant configuration does not match active faults")
        for f in scenario.faults:
            self.record(f, EventType.SCHEDULED, f.start, "validated", actual=False)

    def export_fault_state(self) -> FaultState:
        """Capture owned scheduler state with the scan owner between scans."""
        if self.scenario.infrastructure != "none":
            raise ValueError("checkpoints require an experiment without network infrastructure")
        active = tuple(self.active.values())
        if any(f.category == Category.SENSOR for f in (*active, *self._pending)):
            raise ValueError(
                "active or pending sensor faults require unsupported measurement state"
            )
        return FaultState(
            self.scenario.scenario_id, self.seed, self._baseline.config, active, self._pending
        )

    @classmethod
    def restore(cls, state: ScanState, faults: FaultState) -> "Experiment":
        scenario = Scenario(
            faults.scenario_id, state.simulation, (*faults.active, *faults.pending), (), "none"
        )
        return cls(scenario, faults.seed, state=state, faults=faults)

    def record(
        self,
        fault: Fault,
        event: EventType,
        scheduled: float,
        outcome: str,
        *,
        actual: bool = True,
        wall_elapsed: float | None = None,
    ) -> None:
        self.events.append(
            Event(
                self.run_id,
                self.scenario.scenario_id,
                fault.fault_id,
                fault.category,
                fault.kind,
                fault.target,
                event,
                scheduled,
                self.sim.clock.now_s if actual else None,
                datetime.now(UTC).isoformat() if wall_elapsed is not None else None,
                wall_elapsed,
                fault.parameters,
                outcome,
            )
        )

    def _measure(self, name: str, true_c: float, _start: float) -> float | None:
        value: float | None = true_c
        for fault in self.active.values():
            if fault.category != Category.SENSOR or fault.target != name:
                continue
            match fault.kind:
                case FaultType.SENSOR_BIAS:
                    assert fault.value is not None
                    value = true_c + fault.value
                case FaultType.SENSOR_DRIFT:
                    assert fault.value is not None
                    value = true_c + (self._elapsed - fault.start) * fault.value
                case FaultType.SENSOR_FREEZE:
                    value = self._frozen.setdefault(
                        fault.fault_id, self._last_reported.get(name, true_c)
                    )
                case FaultType.SENSOR_DROPOUT:
                    value = None
                case FaultType.SENSOR_NOISE:
                    assert fault.value is not None
                    value = true_c + self._random[fault.fault_id].uniform(-fault.value, fault.value)
        if value is not None:
            self._last_reported[name] = value
        return value

    def _request(self, fault: Fault) -> None:
        snapshot = self.runtime.snapshot()
        changes: dict[str, object]
        match fault.kind:
            case FaultType.START:
                changes = {"request.run": True}
            case FaultType.STOP_RESET:
                changes = {"request.run": False, "request.reset": True, "request.mode": "AUTO"}
            case FaultType.RESET_WHILE_RUNNING:
                changes = {"request.reset": True}
            case FaultType.MANUAL_LOW_FLOW:
                changes = {
                    "request.mode": "MANUAL",
                    "pump.p101.manual_request": fault.value,
                    "chiller.ch01.manual_request": 100.0,
                }
            case FaultType.INVALID_SETPOINT:
                # A valid change alongside the invalid setpoint proves all-or-nothing mutation.
                changes = {"request.run": False, fault.target: fault.value}
            case FaultType.SETPOINT:
                changes = {fault.target: fault.value}
            case _:
                raise ValueError(f"{fault.kind} is not an operator request")
        try:
            self.runtime.write(changes)
        except (ValueError, TypeError, PermissionError, KeyError) as exc:
            unchanged = self.runtime.snapshot() == snapshot
            self.infrastructure_results[fault.fault_id] = (unchanged, str(exc))
            self.record(fault, EventType.REJECTED, fault.start, str(exc))
        else:
            self.record(fault, EventType.ACTIVE, fault.start, "request accepted")
            self.record(fault, EventType.CLEARED, fault.start, "pulse submitted for this scan")

    def _clear(self) -> None:
        for key, fault in tuple(self.active.items()):
            assert fault.end is not None
            if self._elapsed >= fault.end:
                del self.active[key]
                self.record(fault, EventType.CLEARED, fault.end, "injection removed")

    def _physical_conditions(self) -> tuple[ChilledWaterPlant, float]:
        load = self.sim.config.heat_load_w
        physical = tuple(f for f in self.active.values() if f.category == Category.PHYSICAL)
        baseline = self._baseline.config
        effective = baseline
        for fault in physical:
            assert fault.value is not None
            match fault.kind:
                case FaultType.PUMP_DEGRADATION:
                    pump = replace(
                        baseline.pump,
                        full_speed_shutoff_head_m=(
                            baseline.pump.full_speed_shutoff_head_m * fault.value
                        ),
                    )
                    effective = replace(effective, pump=pump)
                case FaultType.HYDRAULIC_RESTRICTION:
                    loop = replace(
                        baseline.hydraulic_loop,
                        system_resistance_s2_m5=(
                            baseline.hydraulic_loop.system_resistance_s2_m5 * fault.value
                        ),
                    )
                    effective = replace(effective, hydraulic_loop=loop)
                case FaultType.CHILLER_CAPACITY_DERATE:
                    chiller = replace(
                        baseline.chiller,
                        rated_cooling_power_w=baseline.chiller.rated_cooling_power_w * fault.value,
                    )
                    effective = replace(effective, chiller=chiller)
                case FaultType.HIGH_THERMAL_LOAD:
                    load += fault.value
        if physical not in self._plants:
            self._plants[physical] = ChilledWaterPlant(effective)
        return self._plants[physical], load

    def step(self, *, request: Mapping[str, object] | None = None) -> Scan:
        self._elapsed = self.sim.completed_scans * self.scenario.config.dt_s
        self._clear()
        for fault in self._pending:
            if fault.start > self._elapsed:
                continue
            if fault.category == Category.OPERATIONAL:
                self._request(fault)
            else:
                self.active[fault.fault_id] = fault
                self.record(fault, EventType.ACTIVE, fault.start, "injection applied")
        self._pending = tuple(f for f in self._pending if f.start > self._elapsed)
        if request is not None:
            self.runtime.write(request)
        self.sim.plant, load = self._physical_conditions()
        sample = self.sim.step(heat_load_w=load)
        snapshot = self.runtime.snapshot()
        scan = Scan(
            sample,
            {name: snapshot[name] for name in ("plant.chws.temperature", "plant.chwr.temperature")},
        )
        self.scans.append(scan)
        return scan

    def finish(self) -> None:
        self._elapsed = self.sim.completed_scans * self.scenario.config.dt_s
        self._clear()
        for fault in self.active.values():
            assert fault.end is not None
            self.record(fault, EventType.CLEARED, fault.end, "injection removed during teardown")
        self.active.clear()
        self.sim.plant = self._baseline
