"""Deterministic input experiments, not equipment sequencing or autonomous control."""

from packages.domain import ChillerCommand, PlantInputs, PumpCommand
from services.simulator.runner import InputChange


def acceptance_schedule() -> tuple[InputChange, ...]:
    """Four one-minute stages isolate load, chiller action, then pump speed."""
    return (
        InputChange(0.0, PlantInputs(300_000.0, PumpCommand(0.8), ChillerCommand(0.6))),
        InputChange(60.0, PlantInputs(400_000.0, PumpCommand(0.8), ChillerCommand(0.6))),
        InputChange(120.0, PlantInputs(400_000.0, PumpCommand(0.8), ChillerCommand(0.9))),
        InputChange(180.0, PlantInputs(400_000.0, PumpCommand(1.0), ChillerCommand(0.9))),
    )
