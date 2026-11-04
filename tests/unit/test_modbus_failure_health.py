"""One failed polling cycle remains one event across device and transport errors."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from packages.edge.modbus_source import ModbusConfig, ModbusSource
from packages.edge.models import EdgeQuality


@pytest.mark.parametrize(
    "analog,discrete",
    [
        ("device", "timeout"),
        ("device", "short"),
        ("invalid", "timeout"),
        ("good", "timeout"),
        ("device", "device"),
        ("invalid", "good"),
    ],
)
def test_modbus_counts_a_failed_cycle_once_and_marks_health_before_error_records(analog, discrete):
    async def exercise():
        observations = []

        def emit(item):
            observations.append((item, source.health.current))

        source = ModbusSource(ModbusConfig(), emit)
        client = Mock()
        client.connect = AsyncMock(return_value=True)
        registers = [1600, 1280, 12557, 8000, 2, 1]
        if analog == "invalid":
            registers[4] = 99  # Undefined equipment-state encoding.
        client.read_input_registers = AsyncMock(
            return_value=SimpleNamespace(
                isError=lambda: analog == "device", exception_code=4, registers=registers
            )
        )
        client.read_discrete_inputs = AsyncMock(
            return_value=SimpleNamespace(
                isError=lambda: discrete == "device",
                exception_code=4,
                bits=[] if discrete == "short" else [True, False, False],
            )
        )
        if discrete == "timeout":
            client.read_discrete_inputs.side_effect = TimeoutError("FC2 timed out")

        async def stop_after_cycle(_delay):
            raise asyncio.CancelledError

        with (
            patch("packages.edge.modbus_source.AsyncModbusTcpClient", return_value=client),
            patch("packages.edge.modbus_source.asyncio.sleep", new=stop_after_cycle),
            pytest.raises(asyncio.CancelledError),
        ):
            await source.run()

        assert source.health.current.failures == 1
        assert source.health.current.consecutive_failures == 1
        assert source.health.current.last_error is not None
        failed = [
            (item, health) for item, health in observations if item.quality != EdgeQuality.GOOD
        ]
        assert failed
        assert all(not health.healthy and health.failures == 1 for _item, health in failed)
        if discrete in ("timeout", "short"):
            assert sum(item.quality == EdgeQuality.COMMUNICATION_ERROR for item, _ in failed) == 9
        client.close.assert_called_once()

    asyncio.run(exercise())
