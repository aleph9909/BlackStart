"""Disposable real-server lab for tests/demo; never imported by production packages.

PostgreSQL requires a non-root account. Existing installations are not stopped or
modified: every lab owns a temporary cluster/config and random loopback listeners.
"""

import asyncio
import os
import shutil
import signal
import socket
from contextlib import suppress
from pathlib import Path

import asyncpg


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def postgres_bin() -> Path:
    configured = os.environ.get("BLACKSTART_POSTGRES_BIN")
    directory = Path(configured) if configured else Path("/usr/lib/postgresql/16/bin")
    if not (directory / "initdb").is_file():
        found = shutil.which("initdb")
        if found is None:
            raise RuntimeError("PostgreSQL 16 binaries required; set BLACKSTART_POSTGRES_BIN")
        directory = Path(found).parent
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise RuntimeError("Run the disposable PostgreSQL lab as a non-root user")
    return directory


def mosquitto_bin() -> str:
    binary = os.environ.get("BLACKSTART_MOSQUITTO_BIN") or shutil.which("mosquitto")
    if binary is None:
        raise RuntimeError("Mosquitto 2 required; set BLACKSTART_MOSQUITTO_BIN")
    return binary


class Process:
    def __init__(self, arguments: list[str], log: Path) -> None:
        self.arguments, self.log = arguments, log
        self.process: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        if self.process is not None and self.process.returncode is None:
            raise RuntimeError("lab process is already running")
        with self.log.open("ab") as output:
            self.process = await asyncio.create_subprocess_exec(
                *self.arguments, stdout=output, stderr=output
            )

    async def stop(self) -> None:
        if self.process is not None and self.process.returncode is None:
            self.process.send_signal(signal.SIGINT)
            try:
                async with asyncio.timeout(5):
                    await self.process.wait()
            except TimeoutError:
                self.process.kill()
                await self.process.wait()

    def check(self) -> None:
        if self.process is not None and self.process.returncode is not None:
            raise RuntimeError("Lab process exited: " + self.log.read_text()[-4000:])


class Postgres(Process):
    def __init__(self, directory: Path) -> None:
        self.bin = postgres_bin()
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.data = directory / "data"
        self.port = free_port()
        self.dsn = f"postgresql://blackstart@127.0.0.1:{self.port}/postgres"
        super().__init__(
            [
                str(self.bin / "postgres"),
                "-D",
                str(self.data),
                "-p",
                str(self.port),
                "-h",
                "127.0.0.1",
                "-k",
                str(directory),
                "-c",
                "shared_buffers=16MB",
                "-c",
                "max_connections=20",
            ],
            directory / "postgres.log",
        )

    async def initialize(self) -> None:
        result = await asyncio.create_subprocess_exec(
            str(self.bin / "initdb"),
            "-D",
            str(self.data),
            "-A",
            "trust",
            "-U",
            "blackstart",
            "--no-locale",
            "-E",
            "UTF8",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await result.communicate()
        except asyncio.CancelledError:
            if result.returncode is None:
                with suppress(ProcessLookupError):
                    result.terminate()
                await result.wait()
            raise
        if result.returncode != 0:
            raise RuntimeError(output.decode()[-4000:])
        await self.start()

    async def start(self) -> None:
        await super().start()
        try:
            async with asyncio.timeout(10):
                while True:
                    self.check()
                    try:
                        connection = await asyncpg.connect(self.dsn, timeout=0.3)
                        await connection.close()
                        return
                    except (OSError, asyncpg.CannotConnectNowError):
                        await asyncio.sleep(0.05)
        except BaseException:
            await self.stop()
            raise


class Mosquitto(Process):
    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        config = directory / "mosquitto.conf"
        root = "user root\n" if hasattr(os, "geteuid") and os.geteuid() == 0 else ""
        config.write_text(
            root + f"listener {self.port} 127.0.0.1\nallow_anonymous true\npersistence false\n"
        )
        super().__init__([mosquitto_bin(), "-c", str(config)], directory / "mosquitto.log")

    async def start(self) -> None:
        await super().start()
        try:
            async with asyncio.timeout(5):
                while True:
                    self.check()
                    try:
                        _, writer = await asyncio.open_connection("127.0.0.1", self.port)
                        writer.close()
                        await writer.wait_closed()
                        return
                    except OSError:
                        await asyncio.sleep(0.02)
        except BaseException:
            await self.stop()
            raise
