"""Control algorithms for BlackStart."""

from packages.control.proportional import (
    BoundedProportionalController,
    ProportionalControllerConfig,
)

__all__ = ["BoundedProportionalController", "ProportionalControllerConfig"]
