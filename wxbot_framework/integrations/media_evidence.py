"""Diagnostic identities for an approved local media scope; never open a file."""

from pathlib import PurePath

from .. import diagnostics as diag


def locator(value):
    """Only describes the observed *location*, never the bytes there or their equality."""
    scope = diag.current_scope()
    if not scope or not diag.active():
        return None
    if isinstance(value, PurePath):
        value = str(value)
    if type(value) is str and 0 < len(value) <= 216:
        return diag.ref(f"media:{scope}:{value}")
    return None
