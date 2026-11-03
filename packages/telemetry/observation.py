"""Optional process-local timing observers, independent of any metrics backend."""

from collections.abc import Callable
from datetime import datetime

# Real UTC origin and application UTC immediately after the completed acknowledgement.
LatencyObserver = Callable[[datetime, datetime], None]


def notify(observer: LatencyObserver | None, origin: datetime, completed: datetime) -> bool:
    """Instrumentation failure must never change successful storage/publication progress."""
    if observer is None:
        return True
    try:
        observer(origin, completed)
    except Exception:
        return False
    return True
