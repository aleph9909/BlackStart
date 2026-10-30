"""python -m services.industrial_protocols (loopback, development only)."""

import argparse
import asyncio

from services.industrial_protocols.runtime import run_service


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--opcua-port", type=int, default=4840)
    parser.add_argument("--modbus-port", type=int, default=1502)
    parser.add_argument("--dt-s", type=float, default=1.0)
    parser.add_argument("--pace-s", type=float, help="wall seconds per scan; default = dt")
    parser.add_argument("--steps", type=int, help="optional bounded run")
    args = parser.parse_args()
    if any(not 1 <= p <= 65535 for p in (args.opcua_port, args.modbus_port)):
        parser.error("ports must be in 1..65535")
    try:
        asyncio.run(
            run_service(
                host=args.host,
                opcua_port=args.opcua_port,
                modbus_port=args.modbus_port,
                dt_s=args.dt_s,
                pace_s=args.pace_s,
                steps=args.steps,
            )
        )
    except ValueError as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
