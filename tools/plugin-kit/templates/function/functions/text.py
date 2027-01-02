"""Pure expression functions exported by the plugin (manifest revision 2).

Functions must be synchronous, side-effect free and accept exactly the declared
number of positional parameters. Host operations belong in methods instead.
"""
from __future__ import annotations

import re


def slugify(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", str(value).strip().lower())
    return text.strip("-")
