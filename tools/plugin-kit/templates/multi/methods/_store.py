"""Process-local demo table shared by the example methods.

Replace with an external system or a controlled gateway in a real plugin. The
store only lives for the lifetime of the plugin module.
"""
from __future__ import annotations

ITEMS: dict[str, str] = {"demo": "value"}
