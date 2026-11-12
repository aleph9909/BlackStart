"""Detached capture and strict versioned checkpoint files."""

import hashlib
import hmac
import json
import math
import subprocess
from dataclasses import asdict, dataclass, fields, is_dataclass
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import get_args, get_origin, get_type_hints
from uuid import UUID, uuid4

from services.fault_lab.experiment import Experiment, FaultState
from services.fault_lab.scenario import Category, Fault, identifier
from services.simulator.scan import ControlledScan, ScanState

SCHEMA_VERSION = 1
MODEL_VERSION = "blackstart-controlled-scan/1"
MAX_INPUT_BYTES = 1_048_576
MAX_FAULTS = 128


def json_default(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot serialize {type(value).__name__}")


def canonical(value: object) -> bytes:
    return json.dumps(
        value, default=json_default, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def revision() -> str | None:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return None
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path: Path) -> object:
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError("JSON exceeds the 1 MiB input limit")
    try:
        return json.loads(data, object_pairs_hook=_unique)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid or excessively nested JSON") from exc


def _decode(annotation: object, data: object, path: str) -> object:
    """Decode only types reached from the declared checkpoint dataclass schema."""
    args = get_args(annotation)
    origin = get_origin(annotation)
    if origin is UnionType and len(args) == 2 and args[1] is type(None):
        return None if data is None else _decode(args[0], data, path)
    if origin is tuple:
        if not isinstance(data, list):
            raise ValueError(f"{path}: expected array")
        if args[1:] == (Ellipsis,):
            return tuple(_decode(args[0], v, f"{path}[{i}]") for i, v in enumerate(data))
        if len(data) != len(args):
            raise ValueError(f"{path}: array length mismatch")
        return tuple(
            _decode(t, v, f"{path}[{i}]") for i, (t, v) in enumerate(zip(args, data, strict=True))
        )
    if annotation is float:
        if (
            type(data) in (int, float)
            and isinstance(data, int | float)
            and (type(data) is float or int(data).bit_length() <= 1023)
            and math.isfinite(data)
        ):
            return data
        raise ValueError(f"{path}: expected finite number")
    if annotation in (int, str, bool):
        if type(data) is not annotation:
            raise ValueError(f"{path}: expected {annotation}")
        return data
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        try:
            return annotation(data)
        except ValueError as exc:
            raise ValueError(f"{path}: unknown enum value {data!r}") from exc
    if isinstance(annotation, type) and is_dataclass(annotation):
        names = {f.name for f in fields(annotation)}
        if not isinstance(data, dict) or data.keys() != names:
            raise ValueError(f"{path}: expected fields {', '.join(sorted(names))}")
        annotations = get_type_hints(annotation)
        return annotation(
            **{name: _decode(annotations[name], data[name], f"{path}.{name}") for name in names}
        )
    raise TypeError(f"unsupported checkpoint field type: {annotation!r}")


def validate_fault(fault: Fault) -> None:
    raw: dict[str, object] = {
        "id": fault.fault_id,
        "type": fault.kind.value,
        "target": fault.target,
        "start": fault.start,
        "parameters": fault.parameters,
    }
    for key in ("end", "seed", "after"):
        value = getattr(fault, key)
        if value is not None:
            raw[key] = value
    if Fault.parse(raw) != fault:
        raise ValueError(f"invalid fault state: {fault.fault_id}")


def validate_faults(faults: tuple[Fault, ...]) -> None:
    if len(faults) > MAX_FAULTS or len({f.fault_id for f in faults}) != len(faults):
        raise ValueError("fault state requires unique IDs and at most 128 faults")
    for i, fault in enumerate(faults):
        validate_fault(fault)
        if fault.category not in (Category.PHYSICAL, Category.OPERATIONAL):
            raise ValueError("checkpoint requires deterministic physical or operator fault state")
        if fault.end is not None and any(
            earlier.end is not None
            and earlier.target == fault.target
            and max(earlier.start, fault.start) < min(earlier.end, fault.end)
            for earlier in faults[:i]
        ):
            raise ValueError(f"overlapping physical faults for {fault.target}")


@dataclass(frozen=True)
class Checkpoint:
    checkpoint_id: str
    source_revision: str | None
    scan: ScanState
    faults: FaultState | None

    def __post_init__(self) -> None:
        if str(UUID(self.checkpoint_id)) != self.checkpoint_id:
            raise ValueError("checkpoint identity must be a canonical UUID")
        if self.faults is not None:
            faults = self.faults
            identifier(faults.scenario_id)
            validate_faults((*faults.active, *faults.pending))
            previous = (self.scan.completed_scans - 1) * self.scan.simulation.dt_s
            if any(
                f.category != Category.PHYSICAL or f.end is None or not f.start <= previous < f.end
                for f in faults.active
            ) or any(f.start <= previous for f in faults.pending):
                raise ValueError("fault scheduler state disagrees with the completed scan")
            Experiment.restore(self.scan, faults)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(canonical(self._state())).hexdigest()

    def _state(self) -> dict[str, object]:
        return {
            "schema_version": SCHEMA_VERSION,
            "model_version": MODEL_VERSION,
            "scan": asdict(self.scan),
            "faults": None if self.faults is None else asdict(self.faults),
        }

    def document(self) -> dict[str, object]:
        envelope = {
            **self._state(),
            "checkpoint_id": self.checkpoint_id,
            "source_revision": self.source_revision,
            "fingerprint": self.fingerprint,
        }
        return {**envelope, "checksum": hashlib.sha256(canonical(envelope)).hexdigest()}

    @classmethod
    def parse(cls, source: object) -> "Checkpoint":
        keys = {
            "schema_version",
            "model_version",
            "scan",
            "faults",
            "checkpoint_id",
            "source_revision",
            "fingerprint",
            "checksum",
        }
        if not isinstance(source, dict) or source.keys() != keys:
            raise ValueError("checkpoint fields do not match schema")
        if type(source["schema_version"]) is not int or source["schema_version"] != SCHEMA_VERSION:
            raise ValueError("unsupported checkpoint schema version")
        if source["model_version"] != MODEL_VERSION:
            raise ValueError("incompatible simulation model version")
        digest, identity, source_revision = (
            source["fingerprint"],
            source["checkpoint_id"],
            source["source_revision"],
        )
        if not isinstance(digest, str) or not digest.isascii() or len(digest) != 64:
            raise ValueError("invalid checkpoint fingerprint")
        if not isinstance(identity, str) or (
            source_revision is not None and not isinstance(source_revision, str)
        ):
            raise ValueError("invalid checkpoint provenance")
        state = {key: source[key] for key in ("schema_version", "model_version", "scan", "faults")}
        if not hmac.compare_digest(hashlib.sha256(canonical(state)).hexdigest(), digest):
            raise ValueError("checkpoint fingerprint mismatch")
        checksum = source["checksum"]
        envelope = {key: source[key] for key in keys - {"checksum"}}
        if (
            not isinstance(checksum, str)
            or not checksum.isascii()
            or not hmac.compare_digest(hashlib.sha256(canonical(envelope)).hexdigest(), checksum)
        ):
            raise ValueError("checkpoint checksum mismatch")
        scan = _decode(ScanState, source["scan"], "scan")
        faults = (
            None if source["faults"] is None else _decode(FaultState, source["faults"], "faults")
        )
        assert isinstance(scan, ScanState) and (faults is None or isinstance(faults, FaultState))
        return cls(identity, source_revision, scan, faults)


def capture_checkpoint(source: ControlledScan | Experiment) -> Checkpoint:
    """Call from the authoritative owner after a completed scan and publication."""
    if isinstance(source, Experiment):
        return Checkpoint(
            str(uuid4()), revision(), source.sim.export_state(), source.export_fault_state()
        )
    if source.runtime.has_measurement_projection:
        raise ValueError("capture the owning fault experiment to preserve its scheduler")
    return Checkpoint(str(uuid4()), revision(), source.export_state(), None)


def save_checkpoint(checkpoint: Checkpoint, path: Path) -> None:
    payload = canonical(checkpoint.document()) + b"\n"
    if len(payload) > MAX_INPUT_BYTES:
        raise ValueError("checkpoint exceeds the 1 MiB limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents an existing checkpoint from being overwritten accidentally.
    with path.open("xb") as stream:
        stream.write(payload)


def load_checkpoint(path: Path) -> Checkpoint:
    return Checkpoint.parse(read_json(path))
