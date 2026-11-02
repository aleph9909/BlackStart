"""Protocol-neutral industrial definitions; transport identities never own plant truth."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

Scalar = float | bool | str


class Access(Enum):
    READ_ONLY = "R"
    READ_WRITE = "RW"


class Quality(Enum):
    GOOD = "GOOD"
    UNAVAILABLE = "UNAVAILABLE"


class DataType(Enum):
    DOUBLE = "Double"
    BOOLEAN = "Boolean"
    STRING = "String"


class Timing(Enum):
    START = "interval start"
    END = "interval end"
    REQUEST = "request acceptance boundary"


@dataclass(frozen=True)
class TagDefinition:
    name: str
    data_type: DataType
    unit: str
    access: Access
    description: str
    source: str
    classification: str
    timing: Timing


@dataclass(frozen=True)
class TagValue:
    value: Scalar | None
    simulation_time_s: float
    quality: Quality


def registry(definitions: Iterable[TagDefinition]) -> Mapping[str, TagDefinition]:
    result: dict[str, TagDefinition] = {}
    for definition in definitions:
        if definition.name in result:
            raise ValueError(f"duplicate canonical tag: {definition.name}")
        result[definition.name] = definition
    return MappingProxyType(result)


# Source paths refer to SimulationSample (physical), PlantControlOutput (control),
# or the pending PlantControlRequest (request). Conversions are explicit in runtime.py.
D, B, S = DataType.DOUBLE, DataType.BOOLEAN, DataType.STRING
R, RW = Access.READ_ONLY, Access.READ_WRITE
START, END, REQUEST = Timing.START, Timing.END, Timing.REQUEST


def tag(
    name: str,
    dtype: DataType,
    unit: str,
    description: str,
    source: str,
    classification: str,
    timing: Timing = START,
    access: Access = R,
) -> TagDefinition:
    return TagDefinition(name, dtype, unit, access, description, source, classification, timing)


TAGS = registry(
    (
        tag(
            "system.simulation_time",
            D,
            "s",
            "Latest completed interval boundary",
            "physical.end_time_s",
            "clock",
            END,
        ),
        tag(
            "plant.chws.temperature",
            D,
            "°C",
            "Mixed supply inventory temperature",
            "physical.transition.next_state.supply_temperature_k",
            "dynamic state",
            END,
        ),
        tag(
            "plant.chwr.temperature",
            D,
            "°C",
            "Mixed return inventory temperature",
            "physical.transition.next_state.return_temperature_k",
            "dynamic state",
            END,
        ),
        tag(
            "plant.heat_load",
            D,
            "kW",
            "External load held during interval",
            "physical.transition.inputs.heat_load_w",
            "physical input",
        ),
        tag(
            "pump.p101.command",
            D,
            "%",
            "Final applied speed fraction *100",
            "control.inputs.pump_command.value",
            "final physical command",
        ),
        tag(
            "pump.p101.flow",
            D,
            "kg/s",
            "Interval algebraic mass flow",
            "physical.transition.observations.pump.water_flow_kg_s",
            "equipment observation",
        ),
        tag(
            "pump.p101.head",
            D,
            "m",
            "Interval differential head",
            "physical.transition.observations.pump.head_m",
            "equipment observation",
        ),
        tag(
            "pump.p101.differential_pressure",
            D,
            "kPa",
            "Interval differential pressure",
            "physical.transition.observations.pump.differential_pressure_pa",
            "equipment observation",
        ),
        tag(
            "pump.p101.state",
            S,
            "1",
            "OFF/STARTING/RUNNING/STOPPING/FAULTED",
            "control.state.pump.state",
            "equipment state",
        ),
        tag("pump.p101.owner", S, "1", "Actual command owner", "control.pump_owner", "ownership"),
        tag(
            "pump.p101.run_requested",
            B,
            "1",
            "Sequence-derived pump run request",
            "control.pump_run_requested",
            "derived request",
        ),
        tag(
            "chiller.ch01.command",
            D,
            "%",
            "Final gated capacity fraction *100",
            "control.inputs.chiller_command.value",
            "final physical command",
        ),
        tag(
            "chiller.ch01.requested_cooling",
            D,
            "kW",
            "Applied command * rated capacity",
            "physical.transition.observations.chiller.requested_cooling_power_w",
            "equipment observation",
        ),
        tag(
            "chiller.ch01.actual_cooling",
            D,
            "kW",
            "Flow/temperature-limited heat removal",
            "physical.transition.observations.chiller.cooling_power_w",
            "equipment observation",
        ),
        tag(
            "chiller.ch01.leaving_temperature",
            D,
            "°C",
            "Evaporator outlet; unavailable at zero flow",
            "physical.transition.observations.chiller.leaving_temperature_k",
            "equipment observation",
        ),
        tag(
            "chiller.ch01.state",
            S,
            "1",
            "OFF/STARTING/RUNNING/STOPPING/FAULTED",
            "control.state.chiller.state",
            "equipment state",
        ),
        tag(
            "chiller.ch01.owner",
            S,
            "1",
            "Actual command owner",
            "control.chiller_owner",
            "ownership",
        ),
        tag(
            "chiller.ch01.run_requested",
            B,
            "1",
            "Sequence-derived chiller run request",
            "control.chiller_run_requested",
            "derived request",
        ),
        tag(
            "control.chws.process_variable",
            D,
            "°C",
            "Supply temperature used by this PID scan",
            "control.pid.process_variable",
            "controller observation",
        ),
        tag(
            "control.chws.applied_setpoint",
            D,
            "°C",
            "Setpoint used by this PID scan",
            "control.pid.setpoint",
            "applied setpoint",
        ),
        tag(
            "control.chws.error",
            D,
            "K",
            "PID PV minus setpoint",
            "control.pid.error",
            "controller observation",
        ),
        tag(
            "control.chws.output",
            D,
            "%",
            "PID output; distinct from final command",
            "control.pid.output",
            "controller output",
        ),
        tag(
            "control.chws.p_term",
            D,
            "%",
            "Signed proportional contribution *100",
            "control.pid.p_term",
            "controller observation",
        ),
        tag(
            "control.chws.i_term",
            D,
            "%",
            "Signed integral contribution *100",
            "control.pid.i_term",
            "controller observation",
        ),
        tag(
            "control.chws.d_term",
            D,
            "%",
            "Signed derivative contribution *100",
            "control.pid.d_term",
            "controller observation",
        ),
        tag(
            "control.chws.mode",
            S,
            "1",
            "Applied scan mode AUTO/MANUAL",
            "control.state.mode",
            "ownership",
        ),
        tag(
            "request.run",
            B,
            "1",
            "Supervisory run intent (not pump running feedback)",
            "request.run",
            "operator request",
            REQUEST,
            RW,
        ),
        tag(
            "request.reset",
            B,
            "1",
            "One-scan reset pulse; STOP still required by Phase 2",
            "request.reset",
            "operator request",
            REQUEST,
            RW,
        ),
        tag(
            "request.mode",
            S,
            "1",
            "Requested AUTO/MANUAL normal ownership",
            "request.mode",
            "operator request",
            REQUEST,
            RW,
        ),
        tag(
            "control.chws.setpoint",
            D,
            "°C",
            "Requested CHWS setpoint; valid 4-20 °C",
            "request.setpoint_k",
            "setpoint request",
            REQUEST,
            RW,
        ),
        tag(
            "pump.p101.manual_request",
            D,
            "%",
            "Stored manual speed request; valid 0-100 %",
            "request.manual_pump.value",
            "operator request",
            REQUEST,
            RW,
        ),
        tag(
            "chiller.ch01.manual_request",
            D,
            "%",
            "Stored manual capacity request; valid 0-100 %",
            "request.manual_chiller.value",
            "operator request",
            REQUEST,
            RW,
        ),
        tag(
            "permissive.chiller.pump_running",
            B,
            "1",
            "Pump state RUNNING proof",
            "control.permissives.pump_running",
            "permissive state",
        ),
        tag(
            "permissive.chiller.minimum_flow",
            B,
            "1",
            "Previous and resolved current flow proof",
            "control.permissives.minimum_flow",
            "permissive state",
        ),
        tag(
            "permissive.chiller.no_hard_trip",
            B,
            "1",
            "No current or latched hard trip",
            "control.permissives.no_hard_trip",
            "permissive state",
        ),
        tag(
            "interlock.chiller.loss_of_flow",
            B,
            "1",
            "Operating chiller lost proven flow",
            "control.interlocks.loss_of_flow",
            "interlock state",
        ),
        tag(
            "interlock.chiller.pump_unavailable",
            B,
            "1",
            "Operating chiller lost pump RUNNING",
            "control.interlocks.pump_unavailable",
            "interlock state",
        ),
        *(
            tag(
                f"alarm.{name}",
                B,
                "1",
                f"{identity} annunciated active state",
                f"control.state.{source}.active",
                "alarm state",
            )
            for name, identity, source in (
                ("chws_high", "CHWS_HIGH", "high_alarm"),
                ("chws_low", "CHWS_LOW", "low_alarm"),
                ("loss_of_flow", "LOSS_OF_FLOW", "flow_alarm"),
                ("chiller_tripped", "CHILLER_TRIPPED", "trip_alarm"),
            )
        ),
    )
)
