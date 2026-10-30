"""Real OPC UA server: dynamic canonical reads and an explicit request write boundary."""

from datetime import UTC, datetime, timedelta
from functools import partial

from asyncua import ua
from asyncua.common.node import Node
from asyncua.crypto.permission_rules import User, UserRole
from asyncua.server.address_space import AddressSpace, AttributeService
from asyncua.server.server import Server
from asyncua.ua.attribute_ids import AttributeIds
from asyncua.ua.status_codes import StatusCodes

from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Access, DataType, Quality

NAMESPACE_URI = "urn:blackstart:industrial"
DEFAULT_ENDPOINT = "opc.tcp://127.0.0.1:4840/blackstart/"
SIMULATION_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
INTERNAL_USER = User(role=UserRole.Admin)
VARIANTS = {
    DataType.DOUBLE: ua.VariantType.Double,
    DataType.BOOLEAN: ua.VariantType.Boolean,
    DataType.STRING: ua.VariantType.String,
}


def object_path(name: str) -> tuple[str, ...]:
    if name.startswith("plant.chws"):
        return ("Plant", "ChilledWaterLoop", "Supply")
    if name.startswith("plant.chwr"):
        return ("Plant", "ChilledWaterLoop", "Return")
    if name.startswith("plant."):
        return ("Plant", "ChilledWaterLoop")
    if name.startswith("pump."):
        return ("Equipment", "Pump_P101")
    if name.startswith("chiller."):
        return ("Equipment", "Chiller_CH01")
    if name.startswith(("control.", "request.")):
        return ("Controls", "CHWS_Temperature_Control")
    for prefix, folder in (
        ("permissive.", "Permissives"),
        ("interlock.", "Interlocks"),
        ("alarm.", "Alarms"),
    ):
        if name.startswith(prefix):
            return ("Safety", folder)
    return ("System", "Simulation")


class RequestAttributes(AttributeService):
    """One result per UA WriteValue, including validation errors (no service crash).

    asyncua's setter callback cannot return per-item failure StatusCodes. Intercept
    its attribute service instead; never accept client timestamps/status as plant truth.
    Only the internal admin session delegates to the normal address-space writer.
    Remote admin is disabled before the endpoint starts.
    """

    def __init__(self, aspace: AddressSpace, runtime: ProtocolRuntime, namespace: int) -> None:
        super().__init__(aspace)
        self.runtime = runtime
        self.namespace = namespace

    async def write(
        self,
        params: ua.WriteParameters,
        user: User = INTERNAL_USER,
    ) -> list[ua.StatusCode]:
        if user.role == UserRole.Admin:
            return await super().write(params, user)
        results = []
        for item in params.NodesToWrite:
            status = StatusCodes.BadUserAccessDenied
            name = item.NodeId.Identifier
            if (
                item.NodeId.NamespaceIndex == self.namespace
                and isinstance(name, str)
                and name in TAGS
            ):
                definition = TAGS[name]
                if (
                    item.AttributeId == AttributeIds.Value
                    and definition.access == Access.READ_WRITE
                ):
                    dv = item.Value
                    if item.IndexRange:
                        status = StatusCodes.BadIndexRangeInvalid
                    elif dv.Value is None or dv.Value.VariantType != VARIANTS[definition.data_type]:
                        status = StatusCodes.BadTypeMismatch
                    elif dv.StatusCode is not None and not dv.StatusCode.is_good():
                        status = StatusCodes.BadWriteNotSupported
                    else:
                        try:
                            self.runtime.write({name: dv.Value.Value})
                            status = StatusCodes.Good
                        except TypeError:
                            status = StatusCodes.BadTypeMismatch
                        except ValueError:
                            status = StatusCodes.BadOutOfRange
            results.append(ua.StatusCode(ua.UInt32(status)))
        return results


class OpcUaServer:
    def __init__(self, runtime: ProtocolRuntime, endpoint: str = DEFAULT_ENDPOINT) -> None:
        self.runtime = runtime
        self.endpoint = endpoint
        self.server = Server()
        self.namespace = 0
        self.nodes: dict[str, Node] = {}

    def _read(self, name: str, _nodeid: ua.NodeId, _attribute: AttributeIds) -> ua.DataValue:
        value = self.runtime.snapshot()[name]
        return ua.DataValue(
            ua.Variant(
                value.value,
                ua.VariantType.Null if value.value is None else VARIANTS[TAGS[name].data_type],
            ),
            StatusCode=ua.StatusCode(
                ua.UInt32(
                    StatusCodes.Good if value.quality == Quality.GOOD else StatusCodes.BadNoData
                )
            ),
            SourceTimestamp=ua.DateTime.fromtimestamp(
                (SIMULATION_EPOCH + timedelta(seconds=value.simulation_time_s)).timestamp(), UTC
            ),
            ServerTimestamp=ua.DateTime.now(UTC),
        )

    def node_id(self, name: str) -> ua.NodeId:
        return ua.NodeId(ua.String(name), ua.Int16(self.namespace))

    async def start(self) -> None:
        await self.server.init()
        self.server.iserver.allow_remote_admin = False
        self.server.set_identity_tokens([ua.AnonymousIdentityToken])
        self.server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        self.server.set_endpoint(self.endpoint)
        self.server.set_server_name("BlackStart industrial development server")
        self.namespace = await self.server.register_namespace(NAMESPACE_URI)
        root = await self.server.nodes.objects.add_object(
            self.node_id("object/BlackStart"),
            ua.QualifiedName("BlackStart", self.namespace),
        )
        objects: dict[tuple[str, ...], Node] = {(): root}
        for name, definition in TAGS.items():
            path = object_path(name)
            for depth in range(1, len(path) + 1):
                key = path[:depth]
                if key not in objects:
                    objects[key] = await objects[key[:-1]].add_object(
                        self.node_id("object/BlackStart/" + "/".join(key)),
                        ua.QualifiedName(key[-1], self.namespace),
                    )
            initial = {DataType.DOUBLE: 0.0, DataType.BOOLEAN: False, DataType.STRING: ""}
            node = await objects[path].add_variable(
                self.node_id(name),
                ua.QualifiedName(name, self.namespace),
                initial[definition.data_type],
                VARIANTS[definition.data_type],
            )
            await node.write_attribute(
                AttributeIds.Description,
                ua.DataValue(ua.Variant(ua.LocalizedText(definition.description))),
            )
            if definition.access == Access.READ_WRITE:
                await node.set_writable()
            if definition.data_type == DataType.DOUBLE:
                # EUInformation display carries the exact engineering symbol. UnitId=0
                # deliberately avoids claiming an unverified UN/CEFACT numeric code.
                await node.add_property(
                    self.node_id(name + "/EngineeringUnits"),
                    ua.QualifiedName("EngineeringUnits", 0),
                    ua.EUInformation(
                        NamespaceUri=NAMESPACE_URI + ":units",
                        UnitId=0,
                        DisplayName=ua.LocalizedText(definition.unit),
                        Description=ua.LocalizedText(definition.unit),
                    ),
                )
            self.nodes[name] = node
            self.server.set_attribute_value_callback(node.nodeid, partial(self._read, name))
        self.server.iserver.attribute_service = RequestAttributes(
            self.server.iserver.aspace,
            self.runtime,
            self.namespace,
        )
        await self.server.start()

    async def stop(self) -> None:
        await self.server.stop()

    async def __aenter__(self) -> "OpcUaServer":
        try:
            await self.start()
        except BaseException:
            await self.stop()
            raise
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
