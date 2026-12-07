"""Structure-only copies of introspection results.

The introspection cache and the audit log sit in the shared ``.sdc-cache``
tree, which toolsets that make network calls also read. What goes there holds
structure (names, types, counts, constraints), never source values: every
``sample_values`` list is emptied. The tool's own return value keeps them.
"""

from __future__ import annotations

import copy


def structure_only(result: dict) -> dict:
    """Copy of an introspection result with every ``sample_values`` list emptied."""
    safe = copy.deepcopy(result)

    def _strip(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key == "sample_values":
                    obj[key] = []
                else:
                    _strip(value)
        elif isinstance(obj, list):
            for item in obj:
                _strip(item)

    _strip(safe)
    return safe
