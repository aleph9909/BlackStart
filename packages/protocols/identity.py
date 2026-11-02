"""Stable protocol identity/time conventions; no server or plant dependencies."""

from datetime import UTC, datetime

NAMESPACE_URI = "urn:blackstart:industrial"
APPLICATION_URI = "urn:blackstart:server"
PRODUCT_URI = "urn:blackstart"
DEFAULT_ENDPOINT = "opc.tcp://127.0.0.1:4840/blackstart/"
SIMULATION_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
