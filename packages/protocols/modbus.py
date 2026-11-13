"""P-101 VFD TCP device. Registers are a presentation of canonical tags, never state."""

from pymodbus import ModbusDeviceIdentification
from pymodbus.constants import ExcCodes
from pymodbus.datastore import ModbusServerContext
from pymodbus.exceptions import NoSuchIdException
from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import SimDevice

from packages.protocols.modbus_map import DEVICE_ID as DEVICE_ID
from packages.protocols.modbus_map import DISCRETE_INPUTS as DISCRETE_INPUTS
from packages.protocols.modbus_map import INPUT_REGISTERS as INPUT_REGISTERS
from packages.protocols.modbus_map import MANUAL_SPEED_ADDRESS as MANUAL_SPEED_ADDRESS
from packages.protocols.modbus_map import OWNER_CODES as OWNER_CODES
from packages.protocols.modbus_map import STATE_CODES as STATE_CODES
from packages.protocols.modbus_map import Register as Register
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import Quality


class PumpContext(ModbusServerContext):
    """External async datastore using the library's context extension boundary.

    No register-memory mirror and no deprecated stock get/setValues store. Empty
    simdevices keeps pymodbus from replacing this external context with SimCore.
    Restricted to FC 2/3/4/6/16; coils, mask and combined read/write are rejected.
    """

    def __init__(self, runtime: ProtocolRuntime, *, allow_requests: bool = True) -> None:
        self.runtime = runtime
        self.allow_requests = allow_requests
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
        if func_code not in (2, 3, 4, 6, 16):
            return ExcCodes.ILLEGAL_FUNCTION
        if func_code == 4:
            if address < 0 or address + count > len(INPUT_REGISTERS):
                return ExcCodes.ILLEGAL_ADDRESS
            try:
                return [r.encode(snapshot) for r in INPUT_REGISTERS[address : address + count]]
            except (ValueError, KeyError):
                return ExcCodes.DEVICE_FAILURE
        if func_code == 2:
            if address < 0 or address + count > len(DISCRETE_INPUTS):
                return ExcCodes.ILLEGAL_ADDRESS
            state = snapshot["pump.p101.state"]
            if state.quality != Quality.GOOD:
                return ExcCodes.DEVICE_FAILURE
            statuses = [state.value == bit.state for bit in DISCRETE_INPUTS]
            return statuses[address : address + count]
        if func_code in (3, 6, 16):
            if address != MANUAL_SPEED_ADDRESS or count != 1:
                return ExcCodes.ILLEGAL_ADDRESS
            return [Register(address, "pump.p101.manual_request", 0.01).encode(snapshot)]
        return ExcCodes.ILLEGAL_FUNCTION

    async def async_setValues(
        self,
        device_id: int,
        func_code: int,
        address: int,
        values: list[int] | list[bool],
    ) -> ExcCodes | None:
        self._device(device_id)
        if self.allow_requests and func_code in (6, 16):
            if address != MANUAL_SPEED_ADDRESS or len(values) != 1:
                return ExcCodes.ILLEGAL_ADDRESS
            raw = values[0]
            if type(raw) is not int or not 0 <= raw <= 10000:
                return ExcCodes.ILLEGAL_VALUE
            self.runtime.write({"pump.p101.manual_request": raw * 0.01})
            return None
        return ExcCodes.ILLEGAL_FUNCTION


class ModbusServer:
    def __init__(
        self,
        runtime: ProtocolRuntime,
        host: str = "127.0.0.1",
        port: int = 1502,
        *,
        allow_requests: bool = True,
    ) -> None:
        self.runtime = runtime
        self.allow_requests = allow_requests
        self.host, self.port = host, port
        self.server: ModbusTcpServer | None = None

    async def start(self) -> None:
        identity = ModbusDeviceIdentification()  # type: ignore[no-untyped-call]
        identity.VendorName = "BlackStart"
        identity.ProductCode = "P101"
        identity.ProductName = "P-101 simulated VFD / pump controller"
        self.server = ModbusTcpServer(
            PumpContext(self.runtime, allow_requests=self.allow_requests),
            address=(self.host, self.port),
            identity=identity,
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
