"""Tolerant reading of boolean action props.

Kept free of any ``indigo`` import so it can be unit-tested outside Indigo.

An action prop can arrive as a real bool (another plugin calling
``executeAction`` with props built from JSON, or the HTTP API) or as text
(an action configured in Indigo's own dialog, or text-only callers).
"""

_TRUE_TEXT = {"true", "1", "yes", "on"}
_FALSE_TEXT = {"false", "0", "no", "off", ""}


def get_bool_prop(props, key, default, logger=None):
    """Return props[key] as a bool.

    A bool is itself; a number is its truthiness; text is matched
    case-insensitively after trimming. An absent key (or None) returns
    ``default``. Anything unrecognised returns ``default`` and logs one
    warning naming the prop and the value's type.
    """
    value = props.get(key, None)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_TEXT:
            return True
        if text in _FALSE_TEXT:
            return False
    if logger is not None:
        logger.warning(
            "Unrecognised value for '%s' (%s: %s); using default %s"
            % (key, type(value).__name__, repr(value)[:40], default)
        )
    return default
