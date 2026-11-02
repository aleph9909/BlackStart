"""P-101 wire map shared by server presentation and network acquisition."""

from collections.abc import Mapping
from dataclasses import dataclass

from packages.protocols.tags import Quality, TagValue

STATE_CODES = {"OFF": 0, "STARTING": 1, "RUNNING": 2, "STOPPING": 3, "FAULTED": 4}
OWNER_CODES = {"AUTO": 0, "MANUAL": 1, "SEQUENCE": 2, "INTERLOCK": 3}
DEVICE_ID = 1


@dataclass(frozen=True)
class Register:
    address: int
    tag: str
    scale: float = 1.0
    codes: Mapping[str, int] | None = None

    def encode(self, snapshot: Mapping[str, TagValue]) -> int:
        tag = snapshot[self.tag]
        if tag.quality != Quality.GOOD:
            raise ValueError("unavailable tag")
        value = tag.value
        if self.codes is not None:
            if not isinstance(value, str):
                raise ValueError("state/owner must be a string")
            return self.codes[value]
        if not isinstance(value, float):
            raise ValueError("analog must be a Double")
        raw = round(value / self.scale)
        if not 0 <= raw <= 65535:
            raise ValueError("measurement cannot be represented; no wrapping or clamping")
        return raw


INPUT_REGISTERS = (
    Register(0, "pump.p101.flow", 0.01),
    Register(1, "pump.p101.head", 0.01),
    Register(2, "pump.p101.differential_pressure", 0.01),
    Register(3, "pump.p101.command", 0.01),
    Register(4, "pump.p101.state", codes=STATE_CODES),
    Register(5, "pump.p101.owner", codes=OWNER_CODES),
)
# Numeric request deliberately lives at 40017, leaving 40001..40006 unmapped:
# writing an input-register offset as a holding register cannot alias telemetry.
MANUAL_SPEED_ADDRESS = 16


@dataclass(frozen=True)
class DiscreteInput:
    address: int
    canonical_name: str
    state: str


DISCRETE_INPUTS = (
    DiscreteInput(0, "pump.p101.running", "RUNNING"),
    DiscreteInput(1, "pump.p101.starting", "STARTING"),
    DiscreteInput(2, "pump.p101.stopping", "STOPPING"),
)
