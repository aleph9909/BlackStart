# Failure Model

## Phase 0 status

No fault-injection subsystem exists yet. Phase 0 tests exercise deterministic model boundaries, not injected operational failures.

## Planned fault classes

The future failure laboratory will distinguish physical faults (pump degradation, stuck valves, fouling, chiller trips, increased load), sensor faults (bias, drift, frozen values, noise, dropout, spikes, calibration error), communications faults (OPC UA disconnects, Modbus timeouts, MQTT outages, delay, duplication, reordering, edge restarts), and operational faults (bad setpoints, manual overrides, conflicting commands, unavailable equipment starts, isolation conditions, uncleared maintenance states).

Every implemented fault should eventually be explicit, timestamped, observable, reversible where appropriate, and represented in tests. This catalog is a design target, not an implemented capability.
