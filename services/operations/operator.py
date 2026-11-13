"""Local privileged operator interface. The model process does not import this module."""

import asyncio
import json
import os
import socket
import struct
from collections import Counter
from pathlib import Path
from uuid import UUID

from packages.operations.models import Mode, Proposal, Submission, encode
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from services.industrial_protocols.runtime import IndustrialSimulation
from services.operations.gateway import Gateway
from services.operations.ledger import Ledger
from services.operations.proposals import load_investigation
from services.operations.state import reference

SOCKET_NAME = "operator.sock"
MAX_INPUT = 12_000
MAX_RESPONSE = 32_000_000


class Operator:
    def __init__(self, gateway: Gateway, investigations: Path) -> None:
        self.gateway = gateway
        self.investigations = investigations

    def dispatch(self, request: dict[str, object]) -> object:
        command = request["command"]
        gw = self.gateway
        ledger = gw.ledger
        if command == "status":
            mode, epoch = ledger.mode()
            return {
                "mode": mode,
                "epoch": epoch,
                "operator": gw.operator,
                "source_run_id": str(gw.source_run_id) if gw.source_run_id else None,
                "state": reference(gw.observer.current()),
                "gateway_failed": gw.failed,
                "lifecycle_counts": Counter(
                    row["event"] for row in ledger.db.execute("SELECT event FROM audit")
                ),
            }
        if command == "proposals":
            return [dict(row) for row in ledger.db.execute("SELECT id, status FROM actions")]
        if command == "enable-auto":
            gw.set_mode(Mode.BOUNDED_AUTO)
            return {"mode": Mode.BOUNDED_AUTO}
        if command == "disable-auto":
            if ledger.mode()[0] is Mode.BOUNDED_AUTO:
                gw.set_mode(Mode.APPROVAL_ONLY)
            return {"mode": ledger.mode()[0]}
        if command == "enable-approved":
            gw.set_mode(Mode.APPROVAL_ONLY)
            return {"mode": Mode.APPROVAL_ONLY}
        if command == "disable":
            gw.set_mode(Mode.DISABLED)
            return {"mode": Mode.DISABLED}
        if command == "register":
            submission = Submission.model_validate_json(encode(request["submission"]))
            investigation = load_investigation(
                self.investigations / str(submission.investigation_id), submission.investigation_id
            )
            proposal = gw.register(submission, investigation)
            return {"proposal_id": str(proposal.proposal_id), "proposal_digest": proposal.digest}
        if command == "bind-source":
            gw.bind_source(UUID(_string(request, "source_run_id")))
            return {"source_run_id": str(gw.source_run_id)}

        identity = str(UUID(_string(request, "action_id")))
        match command:
            case "inspect":
                row = ledger.action(identity)
                proposal = Proposal.model_validate_json(row["proposal"])
                approval = ledger.db.execute(
                    "SELECT record, consumed_utc FROM approvals WHERE action_id = ?", (identity,)
                ).fetchone()
                return {
                    "proposal": proposal.model_dump(mode="json"),
                    "proposal_digest": proposal.digest,
                    "status": row["status"],
                    "context_fingerprint": row["context"],
                    "approval": (
                        {**dict(approval), "record": json.loads(approval["record"])}
                        if approval is not None
                        else None
                    ),
                }
            case "audit":
                ledger.action(identity)
                return ledger.audit(identity)
            case "approve":
                return {"status": gw.approve(identity, _string(request, "digest"))}
            case "deny":
                gw.deny(identity)
                return {"status": "DENIED"}
            case "execute":
                return {"status": gw.submit_authorized_action(identity)}
            case "reconcile":
                gw.reconcile(identity, _string(request, "note"))
                return {"status": "UNKNOWN", "reconciled": True}
        raise ValueError("unknown operator operation")

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            sock = writer.get_extra_info("socket")
            _, uid, _ = struct.unpack(
                "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            )
            if uid != os.geteuid():
                return
            async with asyncio.timeout(3):
                request = json.loads(await reader.readline())
                if not isinstance(request, dict):
                    raise ValueError("expected an operator request object")
                reply = {"result": self.dispatch(request)}
                writer.write(encode(reply).encode() + b"\n")
                await writer.drain()
        except (KeyError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
            # Input is authenticated local operator data. Bound the response on errors.
            writer.write(encode({"error": str(exc)[:800]}).encode() + b"\n")
        finally:
            writer.close()
            await writer.wait_closed()


def _string(request: dict[str, object], name: str) -> str:
    value = request[name]
    if not isinstance(value, str) or len(value) > 800:
        raise ValueError(f"invalid {name}")
    return value


async def call(root: Path, request: dict[str, object]) -> object:
    async with asyncio.timeout(8):
        reader, writer = await asyncio.open_unix_connection(root / SOCKET_NAME, limit=MAX_RESPONSE)
        try:
            writer.write(encode(request).encode() + b"\n")
            await writer.drain()
            response = json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()
    if "error" in response:
        raise ValueError(response["error"])
    return response["result"]


async def serve(root: Path, investigations: Path, ua_port: int, mb_port: int, pace: float) -> None:
    if not 0.01 <= pace <= 1:
        raise ValueError("wall pacing must be between 0.01 and 1 seconds")
    ledger = Ledger(root)
    path = root / SOCKET_NAME
    try:
        runtime = ProtocolRuntime()
        simulation = IndustrialSimulation(runtime)
        gateway = Gateway(simulation, ledger, None)
        operator = Operator(gateway, investigations)
        path.unlink(missing_ok=True)
        endpoint = f"opc.tcp://127.0.0.1:{ua_port}/blackstart/"
        async with (
            OpcUaServer(runtime, endpoint, allow_requests=False) as ua,
            ModbusServer(runtime, "127.0.0.1", mb_port, allow_requests=False),
            await asyncio.start_unix_server(operator.handle, path, limit=MAX_INPUT) as listener,
        ):
            path.chmod(0o600)
            print(f"{endpoint} Modbus 127.0.0.1:{mb_port} operator {path}", flush=True)

            async def scan() -> None:
                while True:
                    sample = simulation.step()
                    gateway.observe(sample)
                    await ua.publish_snapshot(runtime.snapshot())
                    await asyncio.sleep(pace)

            async def watchdog() -> None:
                while True:
                    gateway.check_timeout()
                    await asyncio.sleep(0.25)

            async with asyncio.TaskGroup() as group:
                group.create_task(scan())
                group.create_task(watchdog())
                group.create_task(listener.serve_forever())
    finally:
        path.unlink(missing_ok=True)
        ledger.close()
