"""python -m services.telemetry_pipeline; external PostgreSQL, MQTT and industrial servers."""

import argparse
import asyncio
import os
import signal
from contextlib import suppress

from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import positive
from packages.edge.opcua_source import OpcUaConfig
from packages.observability.metrics import ServiceMetrics
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.pipeline import TelemetryPipeline


async def serve(args: argparse.Namespace) -> None:
    if args.duration_s is not None:
        positive("duration", args.duration_s)
    pipeline = TelemetryPipeline(
        DatabaseConfig(
            args.postgres_dsn,
            args.schema,
            backoff=Backoff(args.db_retry_initial_s, args.db_retry_cap_s),
        ),
        MqttConfig(
            args.mqtt_host,
            args.mqtt_port,
            args.mqtt_client_id,
            args.mqtt_qos,
            username=os.environ.get("BLACKSTART_MQTT_USERNAME"),
            password=os.environ.get("BLACKSTART_MQTT_PASSWORD"),
            backoff=Backoff(args.mqtt_retry_initial_s, args.mqtt_retry_cap_s),
        ),
        PipelineConfig(
            args.ingress_capacity,
            args.outbox_batch_size,
            args.publish_interval_s,
            args.drain_timeout_s,
        ),
    )
    gateway = (
        None
        if args.outbox_only
        else EdgeGateway(
            opcua=OpcUaConfig(args.opcua_endpoint),
            modbus=ModbusConfig(host=args.modbus_host, port=args.modbus_port),
        )
    )
    consumer: asyncio.Task[None] | None = None
    monitor: asyncio.Task[None] | None = None
    metrics = (
        None
        if args.metrics_port is None
        else ServiceMetrics(
            pipeline,
            gateway,
            host=args.metrics_host,
            port=args.metrics_port,
            sample_interval_s=args.metrics_sample_interval_s,
        )
    )
    try:
        await pipeline.start()
        if metrics is not None:
            await metrics.start()
        print("Telemetry pipeline started (telemetry only)", flush=True)
        if gateway is not None:
            await gateway.start()
            consumer = asyncio.create_task(pipeline.consume(gateway.records()))
        monitor = asyncio.create_task(pipeline.wait())
        tasks = [monitor] if consumer is None else [monitor, consumer]
        # A fatal schema/auth/programming error surfaces immediately, even without arrivals.
        completed, _ = await asyncio.wait(
            tasks, timeout=args.duration_s, return_when=asyncio.FIRST_COMPLETED
        )
        for task in completed:
            await task
    finally:
        try:
            if gateway is not None:
                await gateway.stop()
            if consumer is not None:
                try:
                    async with asyncio.timeout(2):
                        await consumer
                except TimeoutError:
                    consumer.cancel()
                    with suppress(asyncio.CancelledError):
                        await consumer
            if monitor is not None:
                monitor.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor
        finally:
            try:
                if metrics is not None:
                    await metrics.stop()
            finally:
                await pipeline.stop()
        health = pipeline.health
        print(
            f"stored={health.stored_events} duplicates={health.duplicate_events} "
            f"published={health.published_records} pending={health.pending_outbox} "
            f"ingress_dropped={health.ingress_dropped} "
            f"shutdown_unconfirmed={health.shutdown_unconfirmed}",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--postgres-dsn",
        default=os.environ.get("BLACKSTART_POSTGRES_DSN", "postgresql://127.0.0.1/blackstart"),
    )
    parser.add_argument(
        "--schema", default=os.environ.get("BLACKSTART_POSTGRES_SCHEMA", "blackstart")
    )
    parser.add_argument("--mqtt-host", default=os.environ.get("BLACKSTART_MQTT_HOST", "127.0.0.1"))
    parser.add_argument(
        "--mqtt-port", type=int, default=int(os.environ.get("BLACKSTART_MQTT_PORT", "1883"))
    )
    parser.add_argument("--mqtt-client-id", default="blackstart-telemetry")
    parser.add_argument("--mqtt-qos", type=int, default=1)
    parser.add_argument("--ingress-capacity", type=int, default=1024)
    parser.add_argument("--outbox-batch-size", type=int, default=64)
    parser.add_argument("--publish-interval-s", type=float, default=0.2)
    parser.add_argument("--drain-timeout-s", type=float, default=5.0)
    parser.add_argument("--db-retry-initial-s", type=float, default=1.0)
    parser.add_argument("--db-retry-cap-s", type=float, default=5.0)
    parser.add_argument("--mqtt-retry-initial-s", type=float, default=1.0)
    parser.add_argument("--mqtt-retry-cap-s", type=float, default=5.0)
    parser.add_argument("--opcua-endpoint", default="opc.tcp://127.0.0.1:4840/blackstart/")
    parser.add_argument("--modbus-host", default="127.0.0.1")
    parser.add_argument("--modbus-port", type=int, default=1502)
    parser.add_argument("--duration-s", type=float)
    parser.add_argument("--metrics-host", default="127.0.0.1")
    parser.add_argument(
        "--metrics-port", type=int, help="enable the read-only Prometheus endpoint (e.g. 9108)"
    )
    parser.add_argument("--metrics-sample-interval-s", type=float, default=1.0)
    parser.add_argument(
        "--outbox-only", action="store_true", help="publish committed backlog without acquisition"
    )
    args = parser.parse_args()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(serve(args))
        if os.name == "posix":
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
        await task

    try:
        asyncio.run(run())
    except ValueError as error:
        parser.error(str(error))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass


if __name__ == "__main__":
    main()
