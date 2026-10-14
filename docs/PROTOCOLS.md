# Industrial Protocols

## Phase 2 status

BlackStart does not implement an industrial protocol in Phase 2. The simulator is an in-process Python runtime with a CLI.

## Planned roles

### OPC UA — Phase 3

Primary high-level industrial telemetry/control interface with explicit node models, engineering units, timestamps, quality, and narrowly writable setpoints where appropriate.

### Modbus TCP — Phase 3

At least one simulated legacy-style device such as a VFD, pump controller, power meter, or transmitter, with a concrete documented register map.

### MQTT — Phase 5

Asynchronous boundary from normalized edge telemetry/events to downstream consumers. Topic naming, QoS, retained-message behavior, duplicate delivery, ordering limits, and reconnect behavior must be decided explicitly.

## Boundary invariant

Future application and AI layers must not bypass industrial/edge boundaries simply because direct in-process access is easier. An LLM must never connect directly to PLC/OPC/Modbus write interfaces. No protocol dependency is added before the phase that uses it.
