"""Read-only real UA subscriptions, fresh sessions and bounded reconnect attempts."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime

from asyncua import ua
from asyncua.client.client import Client
from asyncua.common.node import Node
from asyncua.common.subscription import DataChangeNotif, Subscription
from asyncua.ua.attribute_ids import AttributeIds
from asyncua.ua.uaerrors import UaError

from packages.edge.catalog import READ_ONLY_POINTS
from packages.edge.health import Backoff, HealthTracker
from packages.edge.models import (
    EdgeQuality,
    SourceClock,
    SourceMetadata,
    SourceProtocol,
    TelemetryRecord,
    positive,
    utc_now,
)
from packages.edge.normalize import from_opcua, record
from packages.protocols.identity import DEFAULT_ENDPOINT, NAMESPACE_URI


@contextmanager
def _translate_request_failure() -> Iterator[None]:
    """asyncua 2.0.1 can wrap socket failures while the connection still looks open."""
    try:
        yield
    except Exception as error:
        if (
            type(error) is Exception
            and str(error) == "Unhandled exception while sending request to OPC UA server"
            and isinstance(error.__cause__, OSError)
        ):
            raise ConnectionError("OPC UA request failed") from error
        raise


@dataclass(frozen=True)
class OpcUaConfig:
    endpoint: str = DEFAULT_ENDPOINT
    publishing_interval_ms: float = 250.0
    sampling_interval_ms: float = 250.0
    queue_size: int = 16
    timeout_s: float = 2.0
    watchdog_s: float = 1.0
    backoff: Backoff = field(default_factory=Backoff)

    def __post_init__(self) -> None:
        for name in ("publishing_interval_ms", "sampling_interval_ms", "timeout_s", "watchdog_s"):
            positive(name, getattr(self, name))
        if type(self.queue_size) is not int or self.queue_size < 1:
            raise ValueError("queue_size must be a positive integer")


class _Handler:
    def __init__(self, source: "OpcUaSource", generation: int, lost: asyncio.Event) -> None:
        self.source, self.generation, self.lost = source, generation, lost
        self.active = True

    def datachange_notification(self, node: Node, _value: object, data: DataChangeNotif) -> None:
        if not self.active:
            return
        name = node.nodeid.Identifier
        if not isinstance(name, str) or name not in READ_ONLY_POINTS:
            return
        at = self.source.clock()
        self.source.emit(
            from_opcua(
                READ_ONLY_POINTS[name],
                data.monitored_item.Value,
                self.source.config.endpoint,
                self.generation,
                at,
            )
        )
        self.source.health.received(at)

    def status_change_notification(self, status: ua.StatusChangeNotification) -> None:
        if status.Status.is_bad():
            self.lost.set()


class OpcUaSource:
    def __init__(
        self,
        config: OpcUaConfig,
        emit: Callable[[TelemetryRecord], None],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.config, self.emit, self.clock = config, emit, clock
        self.health = HealthTracker(SourceProtocol.OPC_UA, config.endpoint)

    async def _monitor(self, client: Client, handler: _Handler) -> Subscription:
        try:
            ns = await client.get_namespace_index(NAMESPACE_URI)
        except ValueError as error:
            raise UaError("BlackStart information-model namespace is unavailable") from error
        subscription = await client.create_subscription(self.config.publishing_interval_ms, handler)
        requests = []
        for i, name in enumerate(READ_ONLY_POINTS, 1):
            params = ua.MonitoringParameters()
            params.ClientHandle = ua.UInt32(i)
            params.SamplingInterval = ua.Duration(self.config.sampling_interval_ms)
            params.QueueSize = ua.UInt32(self.config.queue_size)
            params.DiscardOldest = True
            item = ua.MonitoredItemCreateRequest()
            item.ItemToMonitor.NodeId = ua.NodeId(ua.String(name), ua.Int16(ns))
            item.ItemToMonitor.AttributeId = ua.UInt32(AttributeIds.Value)
            item.MonitoringMode = ua.MonitoringMode.Reporting
            item.RequestedParameters = params
            requests.append(item)
        results = await subscription.create_monitored_items(requests)
        if len(results) != len(requests) or any(isinstance(r, ua.StatusCode) for r in results):
            # Session teardown also deletes any partially-created subscription.
            raise UaError("not all read-only monitored items could be created")
        return subscription

    def _failure_records(self, error: str) -> None:
        at = self.clock()
        for name, spec in READ_ONLY_POINTS.items():
            self.emit(
                record(
                    spec,
                    None,
                    EdgeQuality.COMMUNICATION_ERROR,
                    SourceProtocol.OPC_UA,
                    self.config.endpoint,
                    at,
                    SourceMetadata(
                        name, self.health.current.generation, SourceClock.NOT_PROVIDED, error=error
                    ),
                )
            )

    async def run(self) -> None:
        failures = 0
        try:
            while True:
                self.health.attempting()
                lost = asyncio.Event()
                client = Client(
                    self.config.endpoint,
                    timeout=self.config.timeout_s,
                    watchdog_intervall=self.config.watchdog_s,
                    auto_reconnect=False,
                )
                client.application_uri = "urn:blackstart:edge"
                handler = _Handler(self, self.health.current.generation + 1, lost)
                subscription: Subscription | None = None

                async def disconnected(_error: Exception, signal: asyncio.Event = lost) -> None:
                    signal.set()

                client.connection_lost_callback = disconnected
                try:
                    with _translate_request_failure():
                        await client.connect()
                        subscription = await self._monitor(client, handler)
                    self.health.connected()
                    failures = 0
                    # Library transport/watchdog and subscription status signal loss.
                    # No process-value read/poll loop is used here.
                    await lost.wait()
                    raise ConnectionError("OPC UA connection/subscription lost")
                except (OSError, TimeoutError, UaError) as error:
                    failures += 1
                    message = f"{type(error).__name__}: {error}"
                    self.health.failed(message, disconnected=True)
                    self._failure_records(message)
                finally:
                    handler.active = False
                    if subscription is not None:
                        with suppress(OSError, TimeoutError, UaError), _translate_request_failure():
                            async with asyncio.timeout(self.config.timeout_s):
                                await subscription.delete()
                    with suppress(OSError, TimeoutError, UaError), _translate_request_failure():
                        async with asyncio.timeout(self.config.timeout_s):
                            await client.disconnect()
                    # Also close after a cleanup timeout, without waiting on the dead server.
                    client.disconnect_socket()
                await asyncio.sleep(self.config.backoff.delay(failures))
        finally:
            self.health.stopped()
