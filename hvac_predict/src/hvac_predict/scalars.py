"""Numbers that came from a file or a server, which may be anything at all."""

import math


def finite(value: object) -> float | None:
    """Return a value from outside as a float, or None when it is not a finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        found = float(value)
    except OverflowError:  # an integer can be spelled too large for a float
        return None
    return found if math.isfinite(found) else None


def number(value: object) -> float:
    """Return a value one of the tool's own files holds as a float, or raise if it is not finite."""
    found = finite(value)
    if found is None:
        raise ValueError(value)
    return found
