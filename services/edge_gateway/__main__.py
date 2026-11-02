"""python -m services.edge_gateway; requires independently running Phase 3 servers."""

import argparse
import asyncio

from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import positive
from packages.edge.opcua_source import OpcUaConfig


async def serve(args: argparse.Namespace) -> None:
    backoff = Backoff(args.retry_initial_s, args.retry_cap_s)
    if args.duration_s is not None:
        positive("duration_s", args.duration_s)
    async with EdgeGateway(
        opcua=OpcUaConfig(
            args.opcua_endpoint,
            publishing_interval_ms=args.publishing_ms,
            sampling_interval_ms=args.sampling_ms,
            queue_size=args.queue_size,
            backoff=backoff,
        ),
        modbus=ModbusConfig(
            host=args.modbus_host,
            port=args.modbus_port,
            polling_interval_s=args.poll_s,
            backoff=backoff,
        ),
        buffer_capacity=args.buffer_capacity,
    ) as gateway:
        try:
            async with asyncio.timeout(args.duration_s):
                count = 0
                async for item in gateway.records():
                    count += 1
                    if not args.quiet and (count == 1 or count % args.print_every == 0):
                        print(
                            f"[{item.source_protocol.value}] {item.quality.value} "
                            f"{item.canonical_name} = {item.value} {item.engineering_unit} "
                            f"source={item.source_timestamp} observed={item.observed_timestamp}",
                            flush=True,
                        )
        except TimeoutError:
            pass
        print(
            f"buffer_dropped={gateway.buffer.dropped_records} "
            f"duplicates={gateway.dedupe.duplicate_records}"
        )
        for protocol, health in gateway.health.items():
            print(
                f"{protocol.value}: {health.state.value} reconnects={health.reconnect_count} "
                f"last_error={health.last_error}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opcua-endpoint", default="opc.tcp://127.0.0.1:4840/blackstart/")
    parser.add_argument("--modbus-host", default="127.0.0.1")
    parser.add_argument("--modbus-port", type=int, default=1502)
    parser.add_argument("--poll-s", type=float, default=1.0)
    parser.add_argument("--publishing-ms", type=float, default=250.0)
    parser.add_argument("--sampling-ms", type=float, default=250.0)
    parser.add_argument("--queue-size", type=int, default=16)
    parser.add_argument("--buffer-capacity", type=int, default=1024)
    parser.add_argument("--retry-initial-s", type=float, default=1.0)
    parser.add_argument("--retry-cap-s", type=float, default=5.0)
    parser.add_argument("--duration-s", type=float)
    parser.add_argument("--print-every", type=int, default=20)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    if args.print_every <= 0:
        parser.error("print-every must be positive")
    try:
        asyncio.run(serve(args))
    except ValueError as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
