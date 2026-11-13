"""Real lab-owned loopback listeners and disposable telemetry infrastructure."""

import asyncio
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import asyncpg
from pymodbus.pdu import ModbusPDU

from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import EdgeQuality, SourceProtocol, TelemetryRecord
from packages.edge.opcua_source import OpcUaConfig
from packages.observability.metrics import ServiceMetrics
from packages.protocols.identity import SIMULATION_EPOCH
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.tags import TAGS, Access, Quality
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.pipeline import TelemetryPipeline
from packages.telemetry.serialization import deserialize
from services.fault_lab.experiment import EventType, Experiment
from services.fault_lab.scenario import Category, Check, Fault, FaultType
from services.observability.demo import capture, metric_is, panel_values, validate_panels
from services.observability.development import Grafana, Prometheus, provision_reader
from services.telemetry_pipeline.development import Mosquitto, Postgres, free_port

RETRY = Backoff(0.05, 0.2)
PACE_S = 0.05
WARMUP_S = 375
UA, MB = SourceProtocol.OPC_UA, SourceProtocol.MODBUS_TCP


class NetworkLab:
    def __init__(self, experiment: Experiment, directory: Path) -> None:
        self.experiment = experiment
        self.endpoint = f"opc.tcp://127.0.0.1:{free_port()}/blackstart/"
        self.modbus_port = free_port()
        self.ua = OpcUaServer(experiment.runtime, self.endpoint)
        self.mb = ModbusServer(experiment.runtime, port=self.modbus_port)
        self._ua_lock = asyncio.Lock()
        self._target_locks = {name: asyncio.Lock() for name in ("opcua", "modbus", "mqtt")}
        self._ua_online = True
        self._ua_drop = False
        self.records: list[TelemetryRecord] = []
        self.functions: set[int] = set()
        self.gateway = EdgeGateway(
            opcua=OpcUaConfig(
                self.endpoint,
                publishing_interval_ms=20,
                sampling_interval_ms=10,
                watchdog_s=0.05,
                timeout_s=0.5,
                backoff=RETRY,
            ),
            modbus=ModbusConfig(
                port=self.modbus_port,
                polling_interval_s=0.05,
                timeout_s=0.4,
                backoff=RETRY,
            ),
            buffer_capacity=4096,
        )
        self.origin = 0.0
        self.started = datetime.now(UTC)
        self.broker: Mosquitto | None = None
        self.pipeline: TelemetryPipeline | None = None
        self.postgres: Postgres | None = None
        self.prometheus: Prometheus | None = None
        self.grafana: Grafana | None = None
        self.directory = directory

    def _trace(self, received: bool, pdu: ModbusPDU) -> ModbusPDU:
        if received:
            self.functions.add(pdu.function_code)
        return pdu

    async def _start_modbus(self) -> None:
        await self.mb.start()
        assert self.mb.server is not None
        self.mb.server.trace_pdu = self._trace

    async def _stop_ua(self) -> None:
        async with self._ua_lock:
            self._ua_online = False
            await self.ua.stop()

    async def _start_ua(self) -> None:
        async with self._ua_lock:
            self.ua = OpcUaServer(self.experiment.runtime, self.endpoint)
            await self.ua.start()
            self._ua_online = True

    async def _start_sinks(self, root: Path, stack: AsyncExitStack) -> None:
        self.postgres = Postgres(root / "pg")
        self.broker = Mosquitto(root / "mqtt")
        stack.push_async_callback(self.postgres.stop)
        await self.postgres.initialize()
        stack.push_async_callback(self.broker.stop)
        await self.broker.start()
        self.pipeline = TelemetryPipeline(
            DatabaseConfig(self.postgres.dsn, timeout_s=1, backoff=RETRY),
            MqttConfig(port=self.broker.port, timeout_s=0.5, backoff=RETRY),
            PipelineConfig(ingress_capacity=4096, publish_interval_s=0.02),
        )
        stack.push_async_callback(self.pipeline.stop)
        await self.pipeline.start()
        await self.pipeline.repository.initialize()

    async def _start_monitoring(self, root: Path, stack: AsyncExitStack) -> None:
        assert self.pipeline is not None
        metrics = ServiceMetrics(self.pipeline, self.gateway, port=0, sample_interval_s=1.0)
        stack.push_async_callback(metrics.stop)
        await metrics.start()
        self.prometheus = Prometheus(root / "prometheus", metrics.port)
        stack.push_async_callback(self.prometheus.stop)
        await self.prometheus.start()

    async def _start_dashboards(self, root: Path, stack: AsyncExitStack) -> None:
        assert self.postgres is not None
        password = "read-only-" + root.name
        await provision_reader(self.postgres.dsn, password, isolated=True)
        await self._start_monitoring(root, stack)
        assert self.prometheus is not None
        self.grafana = Grafana(
            root / "grafana",
            postgres_port=self.postgres.port,
            password=password,
            prometheus_url=self.prometheus.url,
        )
        stack.push_async_callback(self.grafana.stop)
        await self.grafana.start()

    async def _records(self) -> AsyncIterator[TelemetryRecord]:
        async for record in self.gateway.records():
            self.records.append(record)
            self.experiment.observations.append(record.to_dict())
            yield record

    async def _consume(self) -> None:
        if self.pipeline is not None:
            await self.pipeline.consume(self._records())
        else:
            async for _ in self._records():
                pass

    async def _scans(self) -> None:
        while len(self.experiment.scans) < self.experiment.scenario.config.steps:
            self.experiment.step()
            async with self._ua_lock:
                if self._ua_online and not self._ua_drop:
                    await self.ua.publish_snapshot(self.experiment.runtime.snapshot())
            await asyncio.sleep(PACE_S)
        self.experiment.finish()

    async def _record_after(
        self,
        index: int,
        protocol: SourceProtocol,
        generation: int,
        name: str | None = None,
    ) -> TelemetryRecord:
        async with asyncio.timeout(12):
            while True:
                for record in self.records[index:]:
                    if (
                        record.source_protocol == protocol
                        and record.quality == EdgeQuality.GOOD
                        and record.metadata.generation >= generation
                        and (name is None or record.canonical_name == name)
                    ):
                        return record
                index = len(self.records)
                await asyncio.sleep(0.02)

    def _elapsed(self) -> float:
        return asyncio.get_running_loop().time() - self.origin

    async def _at(self, elapsed: float) -> None:
        await asyncio.sleep(max(0, elapsed - self._elapsed()))

    def _event(self, f: Fault, event: EventType, scheduled: float, outcome: str) -> None:
        self.experiment.record(f, event, scheduled, outcome, wall_elapsed=self._elapsed())

    async def _industrial_outage(self, fault: Fault, recover_at: float) -> str:
        assert fault.end is not None
        is_ua = fault.kind == FaultType.OPCUA_DISCONNECT
        target, peer = (UA, MB) if is_ua else (MB, UA)
        before = self.gateway.health[target]
        peer_before = self.gateway.health[peer]
        event_index = len(self.experiment.events)
        snapshot = self.experiment.runtime.snapshot()
        intent = {
            name: snapshot[name] for name, tag in TAGS.items() if tag.access == Access.READ_WRITE
        }
        await (self._stop_ua() if is_ua else self.mb.stop())
        self._event(fault, EventType.ACTIVE, fault.start, "lab listener stopped")
        async with asyncio.timeout(12):
            while self.gateway.health[target].healthy or (
                self.gateway.health[target].failures <= before.failures
            ):
                await asyncio.sleep(0.02)
        peer_record = await self._record_after(len(self.records), peer, peer_before.generation)
        assert self.gateway.health[peer].healthy
        assert peer_record.metadata.generation == peer_before.generation
        metric = f'blackstart_edge_source_up{{protocol="{fault.target}"}}'
        if self.prometheus is not None:
            await metric_is(self.prometheus, metric, 0)
        await self._at(recover_at)
        index = len(self.records)
        await (self._start_ua() if is_ua else self._start_modbus())
        self._event(fault, EventType.CLEARED, fault.end, "lab listener restarted")
        observed = await self._record_after(index, target, before.generation + 1)
        assert observed.metadata.source_run_id == self.gateway.source_run_id
        operator_events = self.experiment.events[event_index:]
        if (
            not any(
                e.fault_category == Category.OPERATIONAL and e.event_type == EventType.ACTIVE
                for e in operator_events
            )
            and not intent["request.reset"].value
        ):
            current = self.experiment.runtime.snapshot()
            assert intent == {name: current[name] for name in intent}, "operator request changed"
        if self.prometheus is not None:
            await metric_is(self.prometheus, metric, 1)
        self.experiment.observations.append(
            {
                "evidence": "industrial_recovery",
                "fault_id": fault.fault_id,
                "unaffected_event_id": peer_record.event_id,
                "recovered_event_id": observed.event_id,
                "previous_generation": before.generation,
                "generation": observed.metadata.generation,
                "source_run_id": self.gateway.source_run_id,
            }
        )
        return (
            f"{target.value} unhealthy; {peer.value} acquired in generation "
            f"{peer_record.metadata.generation}; resumed in generation "
            f"{observed.metadata.generation}"
        )

    async def _mqtt_outage(self, fault: Fault, recover_at: float) -> str:
        assert fault.end is not None
        assert self.pipeline is not None and self.broker is not None and self.postgres is not None
        pipeline = self.pipeline
        await self.broker.stop()
        offline = datetime.now(UTC)
        self._event(fault, EventType.ACTIVE, fault.start, "lab Mosquitto stopped")
        stored, failures = pipeline.health.stored_events, pipeline.health.mqtt.failures
        async with asyncio.timeout(12):
            while (
                pipeline.health.stored_events <= stored or pipeline.health.mqtt.failures <= failures
            ):
                await asyncio.sleep(0.02)
        if self.prometheus is not None:
            await metric_is(self.prometheus, "blackstart_mqtt_up", 0)
            await metric_is(self.prometheus, "blackstart_postgres_up", 1)
        await self._at(recover_at)
        connection = await asyncpg.connect(self.postgres.dsn)
        try:
            pending = await connection.fetch(
                "SELECT id, event_id, payload FROM blackstart.mqtt_outbox "
                "WHERE published_at IS NULL AND created_at >= $1 ORDER BY id",
                offline,
            )
            assert pending, "no newly committed outbox rows during broker outage"
            outage_commits = pipeline.health.stored_events - stored
            await self.broker.start()
            self._event(fault, EventType.CLEARED, fault.end, "lab Mosquitto restarted")
            async with asyncio.timeout(20):
                while True:
                    rows = await connection.fetch(
                        "SELECT id, event_id, payload, published_at, qos, attempt_count "
                        "FROM blackstart.mqtt_outbox WHERE id = ANY($1::bigint[]) ORDER BY id",
                        [entry["id"] for entry in pending],
                    )
                    if len(rows) == len(pending) and all(
                        r["published_at"] is not None for r in rows
                    ):
                        break
                    await asyncio.sleep(0.05)
            identities = [deserialize(entry["payload"]).event_id for entry in pending]
            assert (
                identities
                == [entry["event_id"] for entry in pending]
                == [r["event_id"] for r in rows]
            )
            assert all(
                r["payload"] == entry["payload"] and r["qos"] == 1 and r["attempt_count"] >= 1
                for entry, r in zip(pending, rows, strict=True)
            )
        finally:
            await connection.close()
        if self.prometheus is not None:
            await metric_is(self.prometheus, "blackstart_mqtt_up", 1)
        self.experiment.observations.append(
            {
                "evidence": "mqtt_recovery",
                "fault_id": fault.fault_id,
                "commits_during_outage": outage_commits,
                "published_event_ids": identities,
                "qos": 1,
            }
        )
        return (
            f"PostgreSQL committed {outage_commits} more events while broker was down; "
            f"{len(identities)} pending rows acknowledged with unchanged event IDs"
        )

    async def _publication_drop(self, fault: Fault, recover_at: float) -> str:
        assert fault.end is not None
        async with self._ua_lock:
            self._ua_drop = True
            start = self.experiment.sim.clock.now_s
        self._event(fault, EventType.ACTIVE, fault.start, "OPC UA scan publications suppressed")
        generation = self.gateway.health[UA].generation
        await self._record_after(len(self.records), MB, self.gateway.health[MB].generation)
        await self._at(recover_at)
        async with self._ua_lock:
            resume = self.experiment.sim.clock.now_s
            index = len(self.records)
            self._ua_drop = False
        self._event(fault, EventType.CLEARED, fault.end, "OPC UA scan publications resumed")
        clock = "system.simulation_time"
        received = await self._record_after(index, UA, generation, clock)
        assert self.gateway.health[UA].healthy and received.metadata.generation == generation
        assert resume > start and isinstance(received.value, float) and received.value > resume
        assert not any(
            r.source_protocol == UA
            and r.canonical_name == clock
            and isinstance(r.value, float)
            and start < r.value <= resume
            for r in self.records
        ), "suppressed scans appeared in the OPC UA subscription"
        return (
            f"OPC UA remained connected in generation {generation}; scan publications between "
            f"{start:g} and {resume:g} simulation s were skipped without replay"
        )

    async def _wait_prerequisite(self, fault: Fault) -> None:
        if fault.after is None:
            return
        predecessor = next(f for f in self.experiment.scenario.faults if f.fault_id == fault.after)
        async with asyncio.timeout(25):
            while True:
                if predecessor.category == Category.COMMUNICATION:
                    if self.experiment.infrastructure_results.get(
                        predecessor.fault_id, (False, "")
                    )[0]:
                        return
                elif any(
                    event.fault_id == predecessor.fault_id and event.event_type == EventType.CLEARED
                    for event in self.experiment.events
                ):
                    return
                await asyncio.sleep(0.02)

    async def _fault(self, fault: Fault) -> None:
        assert fault.end is not None
        await self._at(fault.start)
        try:
            await self._wait_prerequisite(fault)
            async with self._target_locks[fault.target]:
                recover_at = max(fault.end, self._elapsed() + fault.end - fault.start)
                match fault.kind:
                    case FaultType.MQTT_OUTAGE:
                        evidence = await self._mqtt_outage(fault, recover_at)
                    case FaultType.OPCUA_PUBLICATION_DROP:
                        evidence = await self._publication_drop(fault, recover_at)
                    case _:
                        evidence = await self._industrial_outage(fault, recover_at)
        except (AssertionError, TimeoutError) as exc:
            detail = str(exc) or type(exc).__name__
            self.experiment.infrastructure_results[fault.fault_id] = (False, detail)
            raise RuntimeError(f"{fault.fault_id}: {detail}") from exc
        self.experiment.infrastructure_results[fault.fault_id] = (True, evidence)

    async def _sensor_history(self) -> None:
        experiment = self.experiment
        by_time = {
            round(s.sample.physical.end_time_s * 1e6): (i, s)
            for i, s in enumerate(experiment.scans)
        }
        for fault in experiment.scenario.faults:
            if fault.category != Category.SENSOR:
                continue
            assert fault.end is not None

            def matches(record: TelemetryRecord, fault: Fault = fault) -> bool:
                if record.canonical_name != fault.target or record.source_protocol != UA:
                    return False
                if record.source_timestamp is None or fault.end is None:
                    return False
                timestamp_us = round(
                    (record.source_timestamp - SIMULATION_EPOCH).total_seconds() * 1e6
                )
                found = by_time.get(timestamp_us)
                if found is None:
                    return False
                i, scan = found
                elapsed = i * experiment.scenario.config.dt_s
                if not fault.start <= elapsed < fault.end:
                    return False
                value = scan.temperatures[fault.target]
                expected_quality = (
                    EdgeQuality.UNAVAILABLE
                    if value.quality == Quality.UNAVAILABLE
                    else EdgeQuality.GOOD
                )
                return record.value == value.value and record.quality == expected_quality

            history = self.pipeline is not None
            if self.pipeline is None:
                observed = [r for r in self.records if matches(r)]
            else:
                events = await self.pipeline.repository.history(
                    fault.target,
                    self.started,
                    datetime.now(UTC),
                    source=UA,
                    limit=10_000,
                )
                live = {r.event_id: r for r in self.records}
                observed = [
                    event.record
                    for event in events
                    if matches(event.record) and event.record == live.get(event.record.event_id)
                ]
            evidence = "PostgreSQL and edge" if history else "OPC UA edge subscription"
            ids = {r.event_id for r in observed}
            valid = len(ids) == len(observed) and all(
                r.metadata.source_run_id == experiment.source_run_id for r in observed
            )
            experiment.infrastructure_results[f"history:{fault.fault_id}"] = (
                bool(observed) and valid,
                f"{len(observed)} {evidence} observations matched value, quality, source timestamp "
                "and run identity in the affected scans",
            )

    async def _await_committed_prefix(self) -> None:
        if self.pipeline is None:
            return
        # consume() accepts each yielded record synchronously. The single FIFO writer
        # acknowledges this prefix after commit, while live Modbus polling can continue.
        accepted = len(self.records)
        async with asyncio.timeout(12):
            while True:
                health = self.pipeline.health
                if health.ingress_dropped:
                    raise RuntimeError("telemetry ingress dropped records")
                if health.stored_events + health.duplicate_events >= accepted:
                    return
                await asyncio.sleep(0.02)

    async def _dashboard_evidence(self, screenshots: Path | None) -> None:
        assert self.grafana is not None and self.prometheus is not None
        assert self.pipeline is not None
        trip_history = await self.pipeline.repository.history(
            "interlock.chiller.loss_of_flow",
            self.started,
            datetime.now(UTC),
            source=UA,
        )
        assert any(
            event.record.value is True and event.record.quality == EdgeQuality.GOOD
            for event in trip_history
        ), "PostgreSQL history lacks a GOOD loss-of-flow observation"
        # Check all four provisioned dashboards, including the Controls & Safety trend.
        sql, prom = await validate_panels(self.grafana, require_data=True)
        values = await panel_values(self.grafana, "blackstart-history", "P-101 mass flow")
        safety = await panel_values(
            self.grafana, "blackstart-controls", "Interlock activation history"
        )
        assert "ACTIVE" in safety, "Grafana Controls & Safety lacks the active interlock"
        threshold = self.experiment.sim.controller.config.minimum_flow_kg_s
        assert any(isinstance(v, float) and 0 < v < threshold for v in values), (
            "Grafana P-101 history did not show reduced nonzero flow below the trip threshold"
        )
        count = await capture(self.grafana, screenshots) if screenshots is not None else 0
        self.experiment.infrastructure_results["dashboards"] = (
            True,
            f"{sql} SQL and {prom} PromQL targets, recorded loss-of-flow interlock, "
            f"{count} browser screenshots",
        )

    async def run(
        self,
        screenshots: Path | None = None,
        *,
        monitoring: bool = False,
        inspect: Callable[["NetworkLab"], Awaitable[None]] | None = None,
    ) -> None:
        scenario = self.experiment.scenario
        # Replay the deterministic pre-fault warmup before opening wall-clock schedules.
        first = min(
            (
                f.start
                for f in scenario.faults
                if f.category in (Category.PHYSICAL, Category.SENSOR)
            ),
            default=WARMUP_S,
        )
        while len(self.experiment.scans) < scenario.config.steps - 1 and (
            len(self.experiment.scans) * scenario.config.dt_s < min(WARMUP_S, first)
        ):
            self.experiment.step()

        with TemporaryDirectory(prefix="blackstart-fault-") as temporary:
            root = Path(temporary)

            def save_logs() -> None:
                for source in root.rglob("*.log"):
                    destination = self.directory / "logs" / source.relative_to(root)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, destination)

            async with AsyncExitStack() as stack:
                stack.callback(save_logs)
                stack.push_async_callback(self._stop_ua)
                await self.ua.start()
                stack.push_async_callback(self.mb.stop)
                await self._start_modbus()
                if scenario.infrastructure in ("telemetry", "observability"):
                    await self._start_sinks(root, stack)
                if scenario.infrastructure == "observability":
                    await self._start_dashboards(root, stack)
                elif monitoring:
                    await self._start_monitoring(root, stack)
                await stack.enter_async_context(self.gateway)
                self.experiment.source_run_id = self.gateway.source_run_id
                async with asyncio.TaskGroup() as acquisition:
                    consumer = acquisition.create_task(self._consume())
                    try:
                        await self._record_after(0, UA, 1)
                        await self._record_after(0, MB, 1)
                        self.origin = asyncio.get_running_loop().time()
                        async with asyncio.TaskGroup() as tasks:
                            tasks.create_task(self._scans())
                            for fault in scenario.faults:
                                if fault.category == Category.COMMUNICATION:
                                    tasks.create_task(self._fault(fault))
                        await self._await_committed_prefix()
                        await self._sensor_history()
                        if inspect is not None:
                            await inspect(self)
                        if any(check.check == Check.DASHBOARDS for check in scenario.checks):
                            await self._dashboard_evidence(screenshots)
                        elif screenshots is not None and self.grafana is not None:
                            await capture(self.grafana, screenshots)
                        if self.functions != {2, 4}:
                            raise RuntimeError(
                                f"expected Modbus FC2/FC4 reads, got {self.functions}"
                            )
                        self.experiment.observations.append(
                            {
                                "evidence": "modbus_functions",
                                "received": sorted(self.functions),
                            }
                        )
                    finally:
                        consumer.cancel()
