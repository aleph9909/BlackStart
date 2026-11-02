"""Static acquisition metadata shared with Phase 3; no plant/control/runtime access."""

from packages.edge.models import PointSpec
from packages.protocols.modbus_map import DISCRETE_INPUTS
from packages.protocols.tags import TAGS, Access, DataType

READ_ONLY_POINTS = {
    name: PointSpec(name, d.data_type, d.unit, d.classification)
    for name, d in TAGS.items()
    if d.access == Access.READ_ONLY
}
DISCRETE_POINTS = tuple(
    PointSpec(bit.canonical_name, DataType.BOOLEAN, "1", "derived pump control-state status")
    for bit in DISCRETE_INPUTS
)
