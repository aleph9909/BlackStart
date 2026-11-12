"""Declarative, validated configuration for owned simulation experiments."""

import json
import math
import re
from bisect import bisect_left
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from packages.protocols.runtime import TEMPERATURE_MEASUREMENTS
from services.simulator.runner import SimulationConfig


class Category(StrEnum):
    PHYSICAL = "PHYSICAL"
    SENSOR = "SENSOR"
    COMMUNICATION = "COMMUNICATION"
    OPERATIONAL = "OPERATIONAL"


class FaultType(StrEnum):
    PUMP_DEGRADATION = "PUMP_DEGRADATION"
    HYDRAULIC_RESTRICTION = "HYDRAULIC_RESTRICTION"
    CHILLER_CAPACITY_DERATE = "CHILLER_CAPACITY_DERATE"
    HIGH_THERMAL_LOAD = "HIGH_THERMAL_LOAD"
    SENSOR_BIAS = "SENSOR_BIAS"
    SENSOR_DRIFT = "SENSOR_DRIFT"
    SENSOR_FREEZE = "SENSOR_FREEZE"
    SENSOR_DROPOUT = "SENSOR_DROPOUT"
    SENSOR_NOISE = "SENSOR_NOISE"
    OPCUA_DISCONNECT = "OPCUA_DISCONNECT"
    OPCUA_PUBLICATION_DROP = "OPCUA_PUBLICATION_DROP"
    MODBUS_DISCONNECT = "MODBUS_DISCONNECT"
    MQTT_OUTAGE = "MQTT_OUTAGE"
    INVALID_SETPOINT = "INVALID_SETPOINT"
    MANUAL_LOW_FLOW = "MANUAL_LOW_FLOW"
    RESET_WHILE_RUNNING = "RESET_WHILE_RUNNING"
    STOP_RESET = "STOP_RESET"
    START = "START"
    SETPOINT = "SETPOINT"


@dataclass(frozen=True)
class Contract:
    category: Category
    targets: frozenset[str]
    parameter: str | None = None
    low: float = 0.0
    high: float = 0.0


def contract(
    category: Category,
    target: str,
    parameter: str | None = None,
    low: float = 0.0,
    high: float = 0.0,
) -> Contract:
    return Contract(category, frozenset((target,)), parameter, low, high)


PHYSICAL, SENSOR, COMMUNICATION, OPERATIONAL = Category
CONTRACTS = {
    FaultType.PUMP_DEGRADATION: contract(PHYSICAL, "P-101", "head_factor", 0.001, 1),
    FaultType.HYDRAULIC_RESTRICTION: contract(PHYSICAL, "loop", "resistance_factor", 1, 10_000),
    FaultType.CHILLER_CAPACITY_DERATE: contract(PHYSICAL, "CH-01", "capacity_factor", 0.001, 1),
    FaultType.HIGH_THERMAL_LOAD: contract(PHYSICAL, "external_load", "added_load_w", 1, 2_000_000),
    FaultType.SENSOR_BIAS: Contract(SENSOR, TEMPERATURE_MEASUREMENTS, "offset_c", -100, 100),
    FaultType.SENSOR_DRIFT: Contract(SENSOR, TEMPERATURE_MEASUREMENTS, "rate_c_s", -10, 10),
    FaultType.SENSOR_FREEZE: Contract(SENSOR, TEMPERATURE_MEASUREMENTS),
    FaultType.SENSOR_DROPOUT: Contract(SENSOR, TEMPERATURE_MEASUREMENTS),
    FaultType.SENSOR_NOISE: Contract(SENSOR, TEMPERATURE_MEASUREMENTS, "amplitude_c", 0, 100),
    FaultType.OPCUA_DISCONNECT: contract(COMMUNICATION, "opcua"),
    FaultType.OPCUA_PUBLICATION_DROP: contract(COMMUNICATION, "opcua"),
    FaultType.MODBUS_DISCONNECT: contract(COMMUNICATION, "modbus"),
    FaultType.MQTT_OUTAGE: contract(COMMUNICATION, "mqtt"),
    FaultType.INVALID_SETPOINT: contract(
        OPERATIONAL, "control.chws.setpoint", "setpoint_c", -100, 100
    ),
    FaultType.MANUAL_LOW_FLOW: contract(
        OPERATIONAL, "pump.p101.manual_request", "speed_pct", 0, 24
    ),
    FaultType.RESET_WHILE_RUNNING: contract(OPERATIONAL, "request.reset"),
    FaultType.STOP_RESET: contract(OPERATIONAL, "request.reset"),
    FaultType.START: contract(OPERATIONAL, "request.run"),
    FaultType.SETPOINT: contract(OPERATIONAL, "control.chws.setpoint", "setpoint_c", 4, 20),
}


def number(value: object) -> float:
    if type(value) not in (float, int):
        raise ValueError("expected a finite number")
    assert isinstance(value, float | int)
    if (isinstance(value, int) and value.bit_length() > 1023) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return float(value)


def identifier(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value) is None:
        raise ValueError(f"invalid identifier: {value!r}")
    return value


def fields(value: object, required: set[str], optional: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ValueError(f"expected fields {sorted(required)} and optional {sorted(optional)}")
    return dict(value)


@dataclass(frozen=True)
class Fault:
    fault_id: str
    kind: FaultType
    target: str
    start: float
    end: float | None
    value: float | None
    seed: int | None
    after: str | None

    @property
    def category(self) -> Category:
        return CONTRACTS[self.kind].category

    @property
    def parameters(self) -> dict[str, float]:
        key = CONTRACTS[self.kind].parameter
        return {} if key is None or self.value is None else {key: self.value}

    @classmethod
    def parse(cls, source: object) -> "Fault":
        data = fields(
            source, {"id", "type", "target", "start"}, {"end", "parameters", "seed", "after"}
        )
        name = data["type"]
        if not isinstance(name, str):
            raise ValueError("fault type must be a string")
        kind = FaultType(name)
        rule = CONTRACTS[kind]
        target = data["target"]
        if not isinstance(target, str) or target not in rule.targets:
            raise ValueError(f"unsupported target for {kind}: {target!r}")
        start = number(data["start"])
        end = number(data["end"]) if "end" in data else None
        if start < 0 or (rule.category == OPERATIONAL) != (end is None):
            raise ValueError("operations are pulses; other faults require an interval")
        if end is not None and end <= start:
            raise ValueError("fault end must follow start")
        key = rule.parameter
        params = fields(data.get("parameters", {}), set() if key is None else {key}, set())
        value = None if key is None else number(params[key])
        if value is not None and not rule.low <= value <= rule.high:
            raise ValueError(f"{key} outside [{rule.low}, {rule.high}]")
        if kind == FaultType.INVALID_SETPOINT and value is not None and 4 <= value <= 20:
            raise ValueError(
                "invalid-setpoint scenario requires a value outside 4-20 °COMMUNICATION"
            )
        seed = data.get("seed")
        if "seed" in data and (type(seed) is not int or kind != FaultType.SENSOR_NOISE):
            raise ValueError("only noise accepts an integer fault seed")
        assert seed is None or isinstance(seed, int)
        after = identifier(data["after"]) if "after" in data else None
        if after is not None and rule.category != COMMUNICATION:
            raise ValueError("only communication faults accept an after dependency")
        return cls(identifier(data["id"]), kind, target, start, end, value, seed, after)


def scan_at(time_s: float, config: SimulationConfig) -> int:
    return bisect_left(range(config.steps + 1), time_s, key=lambda i: i * config.dt_s)


class Check(StrEnum):
    NORMAL = "normal"
    PUMP = "pump_degraded"
    RESTRICTION = "restriction_safe"
    TRIP = "same_scan_trip"
    LATCH = "latched_after_clear"
    RESTART = "legitimate_restart"
    CAPACITY = "capacity_limited"
    LOAD = "high_load_response"
    SENSOR = "sensor_response"
    INVALID = "invalid_request_atomic"
    IMPROPER = "reset_refused_in_run"
    ORDER = "simultaneous_order"
    NETWORK = "network_recovery"
    HISTORY = "sensor_history"
    DASHBOARDS = "dashboards"


@dataclass(frozen=True)
class Assertion:
    check: Check
    fault_id: str | None


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    config: SimulationConfig
    faults: tuple[Fault, ...]
    checks: tuple[Assertion, ...]
    infrastructure: str

    @classmethod
    def parse(cls, source: object) -> "Scenario":
        data = fields(
            source,
            {"id", "steps", "faults", "checks"},
            {"dt_s", "heat_load_w", "infrastructure"},
        )
        steps, faults, checks = data["steps"], data["faults"], data["checks"]
        if type(steps) is not int or not 1 <= steps <= 100_000:
            raise ValueError("steps must be an integer in [1, 100000]")
        if not isinstance(faults, list) or not isinstance(checks, list) or not checks:
            raise ValueError("faults and nonempty checks must be arrays")
        config = SimulationConfig(
            steps=steps,
            dt_s=number(data.get("dt_s", 1)),
            heat_load_w=number(data.get("heat_load_w", 300_000)),
        )
        if config.heat_load_w > 2_000_000:
            raise ValueError("baseline heat load exceeds 2 MW")
        infrastructure = data.get("infrastructure", "none")
        if not isinstance(infrastructure, str) or infrastructure not in (
            "none",
            "protocols",
            "telemetry",
            "observability",
        ):
            raise ValueError("unknown infrastructure")
        parsed = tuple(Fault.parse(f) for f in faults)
        by_id = {f.fault_id: f for f in parsed}
        if len(by_id) != len(parsed):
            raise ValueError("fault IDs must be unique")
        for i, f in enumerate(parsed):
            if f.after is not None and f.after not in {earlier.fault_id for earlier in parsed[:i]}:
                raise ValueError("after must reference an earlier fault or operator action")
            if f.category == COMMUNICATION:
                if infrastructure == "none" or (
                    f.kind == FaultType.MQTT_OUTAGE and infrastructure == "protocols"
                ):
                    raise ValueError("communication fault requires matching infrastructure")
                if f.end is None or f.end > 120:
                    raise ValueError("communication schedules must finish within 120 wall seconds")
            elif f.start > (steps - 1) * config.dt_s or (
                f.end is not None and f.end > steps * config.dt_s
            ):
                raise ValueError("simulation fault falls outside the experiment")
            elif f.end is not None and (scan_at(f.start, config) >= scan_at(f.end, config)):
                raise ValueError("fault must affect at least one scan")
            if f.end is not None and any(
                g.end is not None
                and f.target == g.target
                and f.category == g.category
                and (
                    max(f.start, g.start) < min(f.end, g.end)
                    or (f.category == COMMUNICATION and max(f.start, g.start) == min(f.end, g.end))
                )
                for g in parsed[:i]
            ):
                raise ValueError(f"overlapping faults for {f.target}")
        assertions = []
        check_faults = {
            Check.PUMP: {FaultType.PUMP_DEGRADATION},
            Check.RESTRICTION: {FaultType.HYDRAULIC_RESTRICTION},
            Check.TRIP: {
                FaultType.PUMP_DEGRADATION,
                FaultType.HYDRAULIC_RESTRICTION,
                FaultType.MANUAL_LOW_FLOW,
            },
            Check.LATCH: {FaultType.PUMP_DEGRADATION, FaultType.HYDRAULIC_RESTRICTION},
            Check.RESTART: {FaultType.STOP_RESET},
            Check.CAPACITY: {FaultType.CHILLER_CAPACITY_DERATE},
            Check.LOAD: {FaultType.HIGH_THERMAL_LOAD},
            Check.INVALID: {FaultType.INVALID_SETPOINT},
            Check.IMPROPER: {FaultType.RESET_WHILE_RUNNING},
            Check.ORDER: {FaultType.SETPOINT},
            Check.SENSOR: {kind for kind, spec in CONTRACTS.items() if spec.category == SENSOR},
            Check.HISTORY: {kind for kind, spec in CONTRACTS.items() if spec.category == SENSOR},
            Check.NETWORK: {
                kind for kind, spec in CONTRACTS.items() if spec.category == COMMUNICATION
            },
        }
        for item in checks:
            entry = fields(item, {"check"}, {"fault"})
            name = entry["check"]
            if not isinstance(name, str):
                raise ValueError("check must be a string")
            check = Check(name)
            fault_id = identifier(entry["fault"]) if "fault" in entry else None
            if check in check_faults:
                if fault_id is None or fault_id not in by_id:
                    raise ValueError(f"{check} requires a known fault")
                if by_id[fault_id].kind not in check_faults[check]:
                    raise ValueError(f"{check} does not apply to {by_id[fault_id].kind}")
            elif fault_id is not None:
                raise ValueError(f"{check} applies to the entire experiment")
            if check == Check.HISTORY and infrastructure == "none":
                raise ValueError("sensor history requires infrastructure")
            if check == Check.DASHBOARDS and infrastructure != "observability":
                raise ValueError("dashboard checks require observability infrastructure")
            assertions.append(Assertion(check, fault_id))
        return cls(identifier(data["id"]), config, parsed, tuple(assertions), infrastructure)


CATALOG = Path(__file__).with_name("scenarios")


def load(name: str) -> tuple[Scenario, object]:
    path = Path(name)
    if path.suffix != ".json":
        path = CATALOG / f"{identifier(name)}.json"
    data: object = json.loads(path.read_text())
    return Scenario.parse(data), data
