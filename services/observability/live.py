"""Publish one coherent, owner-produced scan to a local observation-only file."""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Quality
from services.simulator.controlled import ControlledSample


class ScanExport:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.run_id = str(uuid4())

    def publish(self, runtime: ProtocolRuntime, sample: ControlledSample) -> None:
        tags = runtime.snapshot()
        observed = datetime.now(UTC).isoformat()
        signals = {
            name: {
                "value": tag.value,
                "quality": tag.quality.value,
                "unit": TAGS[name].unit,
                "simulation_time_s": tag.simulation_time_s,
                "timing": TAGS[name].timing.value,
            }
            for name, tag in tags.items()
        }
        supply, returning = tags["plant.chws.temperature"], tags["plant.chwr.temperature"]
        delta = None
        if isinstance(supply.value, float) and isinstance(returning.value, float):
            delta = returning.value - supply.value
        signals["plant.chw.delta_temperature"] = {
            "value": delta,
            "quality": Quality.GOOD.value if delta is not None else Quality.UNAVAILABLE.value,
            "unit": "K",
            "simulation_time_s": supply.simulation_time_s,
            "timing": TAGS["plant.chws.temperature"].timing.value,
        }
        control = sample.control
        document = {
            "run_id": self.run_id,
            "observed_at": observed,
            "simulation_time_s": sample.physical.end_time_s,
            "signals": signals,
            "request_revision": runtime.request_revision(),
            "alarms": [asdict(alarm) for alarm in control.alarms],
            "sequence": {
                "pump": asdict(control.state.pump),
                "chiller": asdict(control.state.chiller),
            },
        }
        staging = self.path.with_suffix(".tmp")
        with staging.open("w") as stream:
            json.dump(document, stream, allow_nan=False, default=lambda value: value.value)
        staging.replace(self.path)
