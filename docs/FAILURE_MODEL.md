# Failure Model

## Phase 2 status

No fault-injection subsystem exists. The control layer detects actual modeled flow loss
and pump unavailability while the chiller is STARTING/RUNNING/STOPPING, immediately removes
capacity and latches the chiller FAULTED. The acceptance scenario produces flow loss
through a legitimate MANUAL zero-pump command; it does not fabricate telemetry or
motor faults. Restored flow alone cannot restart the chiller: STOP/reset and START
are required. Temperature high/low alarms are advisory abnormal process observations. The generic equipment machine supports
FAULTED, but P-101 has no implemented trip source; pump faults remain future work.

Equipment fault inputs, sensor failures and a configurable communications/physical
fault laboratory remain future work. Physical boundary tests and deterministic operator
scenarios are not claims that these fault classes have been implemented.

## Phase 4 communication recovery

The acquisition layer now handles actual connection failures: independent UA/Modbus
health, explicit COMMUNICATION_ERROR records, bounded retry, fresh UA resubscription
and resumed Modbus polling. Device exceptions remain distinct from transport loss.
Real integration tests and the full-stack demo stop and restart each server while
the other source continues. These are acceptance fixtures, not a configurable fault
injection framework. No sensor/physical faults, delay/reordering laboratory or MQTT
outage model is implemented. Missing disconnected-period data is not reconstructed;
bounded output overflow is measured by a drop counter. See EDGE_GATEWAY.md.

## Planned fault classes

The future failure laboratory will distinguish physical faults (pump degradation, stuck valves, fouling, chiller trips, increased load), sensor faults (bias, drift, frozen values, noise, dropout, spikes, calibration error), communications faults (OPC UA disconnects, Modbus timeouts, MQTT outages, delay, duplication, reordering, edge restarts), and operational faults (bad setpoints, manual overrides, conflicting commands, unavailable equipment starts, isolation conditions, uncleared maintenance states).

Every implemented fault should eventually be explicit, timestamped, observable, reversible where appropriate, and represented in tests. This catalog is a design target, not an implemented capability.
