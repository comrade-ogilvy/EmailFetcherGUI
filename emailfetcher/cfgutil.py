"""Tolerant readers for INI values.

configparser's getboolean/getint raise ValueError on an empty or unparseable
value. A single typo would otherwise abort the entire run before any account is
processed, so absent / blank / malformed is treated as "use the default" and the
run carries on, warning loudly enough to be caught in the logs.
"""

from .log import LOG

_TRUE = {"1", "yes", "true", "on", "y", "t", "enabled", "enable"}
_FALSE = {"0", "no", "false", "off", "n", "f", "disabled", "disable", "none"}


def cfg_bool(section, key, default, where):
    raw = section.get(key)
    if raw is None:
        return default                      # absent -> default
    val = raw.strip().lower()
    if val == "":
        return default                      # present but blank -> default
    if val in _TRUE:
        return True
    if val in _FALSE:
        return False
    LOG.warning("[%s] '%s' has unrecognised value %r; using default (%s).",
                where, key, raw.strip(), default)
    return default


def cfg_int(section, key, default, where):
    raw = section.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        LOG.warning("[%s] '%s' is not an integer (%r); using default (%s).",
                    where, key, raw.strip(), default)
        return default


def cfg_float(section, key, default, where):
    raw = section.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        LOG.warning("[%s] '%s' is not a number (%r); using default (%s).",
                    where, key, raw.strip(), default)
        return default
    if val < 0:
        LOG.warning("[%s] '%s' cannot be negative (%r); using default (%s).",
                    where, key, raw.strip(), default)
        return default
    return val


def cfg_str(section, key, default=None):
    """Return a stripped value, treating a blank value as absent."""
    raw = section.get(key)
    if raw is None:
        return default
    val = raw.strip()
    return val if val else default
