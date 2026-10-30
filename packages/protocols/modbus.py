"""P-101 VFD TCP device. Registers are a presentation of canonical tags, never state."""

import struct
from collections.abc import Mapping
from dataclasses import dataclass

from pymodbus import ModbusDeviceIdentification
from pymodbus.constants import ExcCodes
from pymodbus.datastore import ModbusServerContext
from pymodbus.exceptions import NoSuchIdException
from pymodbus.pdu import ModbusPDU
from pymodbus.pdu.bit_message import WriteSingleCoilRequest
from pymodbus.pdu.exceptionresponse import ExceptionResponse
from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import SimDevice

from packages.protocols.runtime import ProtocolRuntime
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
COILS = {0: "request.run", 1: "request.reset"}


class PumpContext(ModbusServerContext):
    """External async datastore using the library's context extension boundary.

    No register-memory mirror and no deprecated stock get/setValues store. Empty
    simdevices keeps pymodbus from replacing this external context with SimCore.
    Restricted to FC 1/2/3/4/5/6/15/16; mask and combined read/write are rejected.
    """

    def __init__(self, runtime: ProtocolRuntime) -> None:
        self.runtime = runtime
        self.simdevices: list[SimDevice] = []

    def device_ids(self) -> list[int]:
        return [DEVICE_ID]

    @staticmethod
    def _device(device_id: int) -> None:
        if device_id != DEVICE_ID:
            raise NoSuchIdException(str(device_id))  # type: ignore[no-untyped-call]

    async def async_getValues(
        self,
        device_id: int,
        func_code: int,
        address: int,
        count: int = 1,
    ) -> list[int] | list[bool] | ExcCodes:
        self._device(device_id)
        snapshot = self.runtime.snapshot()
        if count < 1:
            return ExcCodes.ILLEGAL_VALUE
        if func_code not in (1, 2, 3, 4, 5, 6, 15, 16):
            return ExcCodes.ILLEGAL_FUNCTION
        if func_code == 4:
            if address < 0 or address + count > len(INPUT_REGISTERS):
                return ExcCodes.ILLEGAL_ADDRESS
            try:
                return [r.encode(snapshot) for r in INPUT_REGISTERS[address : address + count]]
            except (ValueError, KeyError):
                return ExcCodes.DEVICE_FAILURE
        if func_code == 2:
            if address < 0 or address + count > 4:
                return ExcCodes.ILLEGAL_ADDRESS
            state = snapshot["pump.p101.state"]
            flow = snapshot["permissive.chiller.minimum_flow"]
            if state.quality != Quality.GOOD or flow.quality != Quality.GOOD:
                return ExcCodes.DEVICE_FAILURE
            statuses = [state.value == s for s in ("RUNNING", "STARTING", "STOPPING")]
            statuses.append(flow.value is True)
            return statuses[address : address + count]
        if func_code in (3, 6, 16):
            if address != MANUAL_SPEED_ADDRESS or count != 1:
                return ExcCodes.ILLEGAL_ADDRESS
            return [Register(address, "pump.p101.manual_request", 0.01).encode(snapshot)]
        if address < 0 or address + count > len(COILS):
            return ExcCodes.ILLEGAL_ADDRESS
        return [snapshot[COILS[i]].value is True for i in range(address, address + count)]

    async def async_setValues(
        self,
        device_id: int,
        func_code: int,
        address: int,
        values: list[int] | list[bool],
    ) -> ExcCodes | None:
        self._device(device_id)
        if func_code in (6, 16):
            if address != MANUAL_SPEED_ADDRESS or len(values) != 1:
                return ExcCodes.ILLEGAL_ADDRESS
            raw = values[0]
            if type(raw) is not int or not 0 <= raw <= 10000:
                return ExcCodes.ILLEGAL_VALUE
            self.runtime.write({"pump.p101.manual_request": raw * 0.01})
            return None
        if func_code in (5, 15):
            if not values or address < 0 or address + len(values) > len(COILS):
                return ExcCodes.ILLEGAL_ADDRESS
            if any(type(v) is not bool for v in values):
                return ExcCodes.ILLEGAL_VALUE
            self.runtime.write({COILS[address + i]: v for i, v in enumerate(values)})
            return None
        return ExcCodes.ILLEGAL_FUNCTION


class StrictWriteSingleCoil(WriteSingleCoilRequest):
    """pymodbus 3.13 decodes every nonzero coil word as True. Enforce FF00/0000."""

    def decode(self, data: bytes) -> None:
        super().decode(data)
        self.valid_encoding = struct.unpack(">H", data[2:4])[0] in (0, 0xFF00)

    async def datastore_update(
        self,
        context: ModbusServerContext,
        device_id: int,
    ) -> ModbusPDU:
        if not self.valid_encoding:
            return ExceptionResponse(self.function_code, ExcCodes.ILLEGAL_VALUE)
        return await super().datastore_update(context, device_id)


class ModbusServer:
    def __init__(
        self,
        runtime: ProtocolRuntime,
        host: str = "127.0.0.1",
        port: int = 1502,
    ) -> None:
        self.runtime = runtime
        self.host, self.port = host, port
        self.server: ModbusTcpServer | None = None

    async def start(self) -> None:
        identity = ModbusDeviceIdentification()  # type: ignore[no-untyped-call]
        identity.VendorName = "BlackStart"
        identity.ProductCode = "P101"
        identity.ProductName = "P-101 simulated VFD / pump controller"
        self.server = ModbusTcpServer(
            PumpContext(self.runtime),
            address=(self.host, self.port),
            identity=identity,
            custom_pdu=[StrictWriteSingleCoil],
        )
        await self.server.serve_forever(background=True)

    async def stop(self) -> None:
        if self.server is not None:
            await self.server.shutdown()  # type: ignore[no-untyped-call]

    async def __aenter__(self) -> "ModbusServer":
        try:
            await self.start()
        except BaseException:
            await self.stop()
            raise
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
