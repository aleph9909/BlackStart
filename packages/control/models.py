"""Control intent and immutable snapshots, separate from physical plant state."""

from dataclasses import dataclass, field
from enum import Enum

from packages.control.alarms import AlarmState
from packages.control.equipment import EquipmentStatus
from packages.control.pid import PIDConfig, PIDObservation, PIDState
from packages.domain import ChillerCommand, PlantInputs, PumpCommand
from packages.domain.models import require_non_negative, require_positive


class ControlMode(Enum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"


@dataclass(frozen=True)
class PlantControlRequest:
    run: bool = False
    mode: ControlMode = ControlMode.AUTO
    setpoint_k: float = 280.15
    manual_pump: PumpCommand = field(default_factory=lambda: PumpCommand(0.8))
    manual_chiller: ChillerCommand = field(default_factory=lambda: ChillerCommand(0.6))
    reset: bool = False

    def __post_init__(self) -> None:
        require_positive("setpoint_k", self.setpoint_k)
        if not isinstance(self.mode, ControlMode):
            raise TypeError("mode must be a ControlMode")
        PlantInputs(0, self.manual_pump, self.manual_chiller)
        if not isinstance(self.run, bool) or not isinstance(self.reset, bool):
            raise TypeError("run and reset must be booleans")


@dataclass(frozen=True)
class PlantControllerConfig:
    pid: PIDConfig = field(default_factory=PIDConfig)
    auto_pump: PumpCommand = field(default_factory=lambda: PumpCommand(0.8))
    minimum_flow_kg_s: float = 5.0
    pump_start_s: float = 3.0
    chiller_start_s: float = 5.0
    chiller_stop_s: float = 3.0
    pump_stop_s: float = 5.0
    high_temperature_k: float = 285.15
    low_temperature_k: float = 278.15
    alarm_hysteresis_k: float = 0.5
    temperature_alarm_delay_s: float = 5.0

    def __post_init__(self) -> None:
        if not 0 <= self.pid.output_min < self.pid.output_max <= 1:
            raise ValueError("chiller PID bounds must be inside [0, 1]")
        if self.pid.output_min != 0:
            raise ValueError("chiller PID minimum must be zero to track safety shutdown")
        PlantInputs(0, self.auto_pump, ChillerCommand(0))
        for name in ("minimum_flow_kg_s", "high_temperature_k", "low_temperature_k"):
            require_positive(name, getattr(self, name))
        for name in (
            "pump_start_s",
            "chiller_start_s",
            "chiller_stop_s",
            "pump_stop_s",
            "alarm_hysteresis_k",
            "temperature_alarm_delay_s",
        ):
            require_non_negative(name, getattr(self, name))
        if self.low_temperature_k >= self.high_temperature_k:
            raise ValueError("low temperature threshold must be below high threshold")


@dataclass(frozen=True)
class ChillerPermissives:
    pump_running: bool
    minimum_flow: bool
    no_hard_trip: bool

    @property
    def all_satisfied(self) -> bool:
        return self.pump_running and self.minimum_flow and self.no_hard_trip


@dataclass(frozen=True)
class ChillerInterlocks:
    loss_of_flow: bool = False
    pump_unavailable: bool = False

    @property
    def tripped(self) -> bool:
        return self.loss_of_flow or self.pump_unavailable


@dataclass(frozen=True)
class PlantControlState:
    pump: EquipmentStatus = field(default_factory=EquipmentStatus)
    chiller: EquipmentStatus = field(default_factory=EquipmentStatus)
    pid: PIDState = field(default_factory=PIDState)
    mode: ControlMode = ControlMode.AUTO
    last_pump_command: PumpCommand = field(default_factory=lambda: PumpCommand(0))
    last_chiller_command: ChillerCommand = field(default_factory=lambda: ChillerCommand(0))
    high_alarm: AlarmState = field(default_factory=lambda: AlarmState("CHWS_HIGH"))
    low_alarm: AlarmState = field(default_factory=lambda: AlarmState("CHWS_LOW"))
    flow_alarm: AlarmState = field(default_factory=lambda: AlarmState("LOSS_OF_FLOW"))
    trip_alarm: AlarmState = field(default_factory=lambda: AlarmState("CHILLER_TRIPPED"))


@dataclass(frozen=True)
class PlantControlOutput:
    state: PlantControlState
    request: PlantControlRequest
    inputs: PlantInputs
    permissives: ChillerPermissives
    interlocks: ChillerInterlocks
    pid: PIDObservation
    pump_owner: str
    chiller_owner: str
    pump_run_requested: bool
    chiller_run_requested: bool

    @property
    def plant_state(self) -> str:
        pump, chiller = self.state.pump.state.value, self.state.chiller.state.value
        if "FAULTED" in (pump, chiller):
            return "FAULTED"
        if pump == chiller == "OFF":
            return "OFF"
        if not self.request.run or "STOPPING" in (pump, chiller):
            return "STOPPING"
        return "RUNNING" if pump == chiller == "RUNNING" else "STARTING"

    @property
    def alarms(self) -> tuple[AlarmState, ...]:
        s = self.state
        return s.high_alarm, s.low_alarm, s.flow_alarm, s.trip_alarm
