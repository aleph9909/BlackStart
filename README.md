# BlackStart

BlackStart is intended to become:

> A simulated industrial cooling plant and physical-AI deployment laboratory combining
> process simulation, controls, industrial protocols, edge telemetry, fault injection,
> digital twins, and constrained AI operations.

**Current phase: Phase 0 — Genesis.**

Today, the repository implements only a deterministic chilled-water simulation vertical
slice:

- a fixed-step simulation clock independent of wall-clock time;
- typed process inputs, normalized commands, plant state, and simulation samples;
- a two-node lumped thermal model for chilled-water supply and return;
- one bounded proportional controller;
- a runnable CLI demonstration;
- unit tests for determinism, physical directionality, conservation, bounds, finiteness,
  and clock behavior;
- `ruff`, `mypy`, `pytest`, and GitHub Actions CI.

It does **not** yet implement a full chilled-water plant, PID control, equipment sequencing,
OPC UA, Modbus, MQTT, persistence, fault injection, a digital twin, an AI agent, or a
frontend. Those belong to later phases in [`ROADMAP.md`](ROADMAP.md).

## Run the Phase 0 simulation

Requires Python 3.12+.

```bash
python -m pip install -e ".[dev]"
python -m services.simulator
```

A longer or customized deterministic run:

```bash
python -m services.simulator --steps 300 --dt-s 1 --heat-load-kw 300 --print-every 30
```

The CLI prints simulated time, heat load, the shared normalized pump/chiller command,
water flow, supply temperature, return temperature, and cooling power.

## Quality gates

Run the same gates used in CI:

```bash
ruff check .
mypy packages services
pytest
```

## Phase 0 model

The physical model is intentionally small but equation-based rather than synthetic
telemetry. It represents two well-mixed water thermal masses:

1. a **return node**, where the external heat load adds energy;
2. a **supply node**, where the chiller removes energy.

Water flow transports heat from return to supply. A single normalized command currently
drives both pump flow and chiller cooling capacity. The proportional controller adjusts
that command to move supply temperature toward 7 °C.

See [`docs/PHYSICS.md`](docs/PHYSICS.md) for equations, units, assumptions, and model
limitations, and [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the current architecture.

## Repository map

```text
.
├── .github/workflows/ci.yml
├── AGENTS.md
├── CONTEXT.md
├── ROADMAP.md
├── README.md
├── pyproject.toml
├── docs/
│   ├── ARCHITECTURE.md
│   ├── DOMAIN_MODEL.md
│   ├── FAILURE_MODEL.md
│   ├── PHYSICS.md
│   ├── PROTOCOLS.md
│   ├── SAFETY_MODEL.md
│   └── DECISIONS/
│       └── ADR-0001-phase-0-boundaries.md
├── packages/
│   ├── control/
│   ├── domain/
│   └── physics/
├── services/
│   └── simulator/
└── tests/
    └── unit/
```

The repository deliberately avoids empty placeholder services for future phases. New
boundaries should be added when they acquire real implementation.
