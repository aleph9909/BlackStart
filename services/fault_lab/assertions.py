"""Evaluate scenario checks against completed scans or acquired evidence."""

import math
from dataclasses import dataclass

from packages.control.equipment import EquipmentState
from packages.protocols.tags import Quality
from services.fault_lab.experiment import EventType, Experiment
from services.fault_lab.scenario import Assertion, Category, Check, FaultType, scan_at


@dataclass(frozen=True)
class Result:
    check: str
    fault_id: str | None
    passed: bool
    evidence: str


def evaluate(experiment: Experiment, assertion: Assertion) -> Result:
    check, fault_id = assertion.check, assertion.fault_id
    passed, evidence = _evaluate(experiment, check, fault_id)
    return Result(check.value, fault_id, passed, evidence)


def _evaluate(ex: Experiment, check: Check, fault_id: str | None) -> tuple[bool, str]:
    if not ex.scans:
        return False, "No completed physical scans"
    if check == Check.DASHBOARDS:
        return ex.infrastructure_results.get("dashboards", (False, "Dashboards were not queried"))
    if check == Check.NORMAL:
        latest = ex.scans[-1].sample
        error = (
            latest.physical.transition.next_state.supply_temperature_k - latest.control.pid.setpoint
        )
        return (
            latest.control.plant_state == "RUNNING" and abs(error) <= 0.2,
            f"{latest.control.plant_state}, CHWS error {error:.3f} K",
        )
    assert fault_id is not None
    if check in (Check.NETWORK, Check.HISTORY, Check.INVALID):
        key = f"history:{fault_id}" if check == Check.HISTORY else fault_id
        return ex.infrastructure_results.get(key, (False, "Required outcome was not observed"))
    fault = next(f for f in ex.scenario.faults if f.fault_id == fault_id)
    dt = ex.scenario.config.dt_s
    start = scan_at(fault.start, ex.scenario.config)
    end = start + 1 if fault.end is None else scan_at(fault.end, ex.scenario.config)
    if start >= len(ex.scans):
        return False, "No completed scan at scheduled start"
    prior = ex.scans[max(0, start - 1)].sample
    current = ex.scans[start].sample
    window = ex.scans[start:end]
    cfg = ex.sim.controller.config
    pump0 = prior.physical.transition.observations.pump
    pump = current.physical.transition.observations.pump
    ctl = current.control
    if check == Check.PUMP:
        return (
            0 < pump.water_flow_kg_s < pump0.water_flow_kg_s
            and 0 < pump.head_m < pump0.head_m
            and 0 < pump.differential_pressure_pa < pump0.differential_pressure_pa,
            f"Flow {pump0.water_flow_kg_s:.3f} → {pump.water_flow_kg_s:.3f} kg/s, "
            f"head {pump0.head_m:.3f} → {pump.head_m:.3f} m, "
            f"ΔP {pump0.differential_pressure_pa / 1000:.3f} → "
            f"{pump.differential_pressure_pa / 1000:.3f} kPa",
        )
    if check == Check.RESTRICTION:
        return (
            cfg.minimum_flow_kg_s <= pump.water_flow_kg_s < pump0.water_flow_kg_s
            and all(
                s.sample.control.plant_state == "RUNNING"
                and s.sample.control.permissives.minimum_flow
                for s in window
            ),
            f"Flow {pump.water_flow_kg_s:.3f} kg/s with "
            f"minimum {cfg.minimum_flow_kg_s:.3f} kg/s, {ctl.plant_state}",
        )
    if check == Check.TRIP:
        return (
            prior.control.plant_state == "RUNNING"
            and prior.control.inputs.chiller_command.value > 0
            and pump.water_flow_kg_s < cfg.minimum_flow_kg_s
            and not ctl.permissives.minimum_flow
            and ctl.interlocks.loss_of_flow
            and ctl.inputs.chiller_command.value == 0
            and ctl.state.chiller.state == EquipmentState.FAULTED
            and current.physical.transition.observations.chiller.cooling_power_w == 0,
            f"Scan start {current.physical.start_time_s:g} s, "
            f"{pump.water_flow_kg_s:.3f} kg/s, flow proof {ctl.permissives.minimum_flow}, "
            f"loss interlock {ctl.interlocks.loss_of_flow}, "
            f"command {ctl.inputs.chiller_command.value:.3f}, "
            f"CH-01 {ctl.state.chiller.state.value}",
        )
    if check == Check.LATCH:
        if end + 1 >= len(ex.scans):
            return False, "No post-clear scans for hydraulic and latch proof"
        cleared = ex.scans[end].sample
        proven = ex.scans[end + 1].sample
        flow = cleared.physical.transition.observations.pump.water_flow_kg_s
        return (
            flow >= cfg.minimum_flow_kg_s
            and proven.control.permissives.minimum_flow
            and all(
                s.control.state.chiller.state == EquipmentState.FAULTED
                and s.control.inputs.chiller_command.value == 0
                for s in (cleared, proven)
            ),
            f"Flow recovered to {flow:.3f} kg/s at {cleared.physical.start_time_s:g} s, "
            f"next-scan proof {proven.control.permissives.minimum_flow}, "
            f"CH-01 {proven.control.state.chiller.state.value}",
        )
    if check == Check.RESTART:
        before = ex.scans[max(0, start - 1)].sample.control
        following = [s.sample.control for s in ex.scans[start:]]
        reset = next(
            (
                i
                for i, c in enumerate(following)
                if c.request.reset
                and not c.request.run
                and c.state.chiller.state == EquipmentState.OFF
            ),
            None,
        )
        restarted = reset is not None and any(
            c.request.run and c.plant_state == "RUNNING" and c.inputs.chiller_command.value > 0
            for c in following[reset + 1 :]
        )
        return before.state.chiller.state == EquipmentState.FAULTED and restarted, (
            f"Prior CH-01 {before.state.chiller.state.value}, "
            f"STOP/reset observed {reset is not None}, later active cooling {restarted}"
        )
    if check == Check.IMPROPER:
        return (
            ctl.request.run
            and ctl.request.reset
            and ctl.state.chiller.state == EquipmentState.FAULTED
            and ctl.inputs.chiller_command.value == 0,
            f"RUN={ctl.request.run}, reset={ctl.request.reset}, "
            f"CH-01 {ctl.state.chiller.state.value}, command {ctl.inputs.chiller_command.value:g}",
        )
    if check == Check.ORDER:
        actual = [
            e.fault_id
            for e in ex.events
            if e.event_type == EventType.ACTIVE
            and e.actual_simulation_time_s == current.physical.start_time_s
            and e.fault_type == FaultType.SETPOINT
        ]
        expected = [
            f.fault_id
            for f in ex.scenario.faults
            if f.kind == FaultType.SETPOINT
            and (start == 0 or f.start > (start - 1) * dt)
            and f.start <= start * dt
        ]
        return (
            len(actual) >= 2
            and actual == expected
            and actual[-1] == fault_id
            and fault.value is not None
            and ctl.request.setpoint_k == fault.value + 273.15,
            f"Accepted order {actual}, applied setpoint {ctl.request.setpoint_k - 273.15:.3f} °C",
        )
    if check in (Check.CAPACITY, Check.LOAD):
        assert fault.value is not None
        last = window[-1].sample
        before_transition = prior.physical.transition
        after = last.physical.transition
        peak = max(s.sample.control.pid.output for s in window)
        peak_cooling = max(
            s.sample.physical.transition.observations.chiller.cooling_power_w for s in window
        )
        delta_supply = (
            after.next_state.supply_temperature_k
            - before_transition.next_state.supply_temperature_k
        )
        delta_return = (
            after.next_state.return_temperature_k
            - before_transition.next_state.return_temperature_k
        )
        rated = ex.sim.plant.config.chiller.rated_cooling_power_w
        capacity = rated * fault.value if check == Check.CAPACITY else rated
        safe = all(not s.sample.control.interlocks.tripped for s in window)
        demand = peak > prior.control.pid.output and delta_supply > 0 and delta_return > 0
        load_ok = check != Check.LOAD or (
            after.inputs.heat_load_w == before_transition.inputs.heat_load_w + fault.value
            and any(
                s.sample.control.state.high_alarm.active
                and s.sample.control.pid.process_variable > cfg.high_temperature_k
                for s in window
            )
        )
        return safe and demand and load_ok and 0 < peak_cooling <= capacity, (
            f"CHWS +{delta_supply:.3f} K, CHWR +{delta_return:.3f} K, "
            f"PID {prior.control.pid.output:.3f} → peak {peak:.3f}, "
            f"cooling peak {peak_cooling / 1000:.3f} kW, rated limit {capacity / 1000:.3f} kW, "
            f"advisory active {last.control.state.high_alarm.active}, hard trip {not safe}"
        )
    if check == Check.SENSOR:
        return _sensor(ex, start, end, fault_id)
    raise AssertionError(f"unhandled check: {check}")


def _sensor(ex: Experiment, start: int, end: int, fault_id: str) -> tuple[bool, str]:
    fault = next(f for f in ex.scenario.faults if f.fault_id == fault_id)
    kind, target = fault.kind, fault.target
    previous = next(
        (
            v
            for scan in reversed(ex.scans[:start])
            if isinstance((v := scan.temperatures[target].value), float)
        ),
        None,
    )
    changes: list[tuple[float, object, str]] = []
    passed = True
    for i in range(start, min(end + 1, len(ex.scans))):
        scan = ex.scans[i]
        state = scan.sample.physical.transition.next_state
        true_c = (
            state.supply_temperature_k
            if target == "plant.chws.temperature"
            else state.return_temperature_k
        ) - 273.15
        if i == end and any(
            other.category == Category.SENSOR
            and other.target == target
            and other.end is not None
            and other.start <= i * ex.scenario.config.dt_s < other.end
            for other in ex.scenario.faults
        ):
            break
        measurement = scan.temperatures[target]
        expected: float | None = true_c
        if i < end:
            match kind:
                case FaultType.SENSOR_BIAS:
                    assert fault.value is not None
                    expected = true_c + fault.value
                case FaultType.SENSOR_DRIFT:
                    assert fault.value is not None
                    expected = true_c + (i * ex.scenario.config.dt_s - fault.start) * fault.value
                case FaultType.SENSOR_FREEZE:
                    expected = (
                        previous
                        if isinstance(previous, float)
                        else (changes[0][0] if changes else true_c)
                    )
                case FaultType.SENSOR_DROPOUT:
                    expected = None
                case FaultType.SENSOR_NOISE:
                    assert fault.value is not None
                    value = measurement.value
                    passed &= (
                        isinstance(value, float) and abs(value - true_c) <= fault.value + 1e-10
                    )
                    expected = value if isinstance(value, float) else true_c
        passed &= measurement.quality == (Quality.UNAVAILABLE if expected is None else Quality.GOOD)
        passed &= (
            measurement.value is None
            if expected is None
            else isinstance(measurement.value, float) and math.isclose(measurement.value, expected)
        )
        passed &= measurement.simulation_time_s == scan.sample.physical.end_time_s
        changes.append((true_c, measurement.value, measurement.quality.value))
    if kind == FaultType.SENSOR_NOISE and fault.value:
        passed &= any(a != b for a, b, _ in changes)
    return passed, f"True °C, reported °C, quality at start {changes[0]}, last {changes[-1]}"
