"""Capability matching for unsupported fact patterns.

Matching a capability only describes a reusable semantic shape. It does not
claim that a renderer or a user-controlled syscall path is available.
"""

from __future__ import annotations

import re
from typing import Any


_CAPABILITIES = (
    {
        "name": "scalar_flags",
        "pattern": re.compile(r"(?:^|\.)(?:flags|ki_flags)$"),
        "relations": ("<", "<=", ">", ">=", "==", "!="),
        "renderer": None,
    },
    {
        "name": "scalar_numeric",
        "pattern": re.compile(r"(?:^|\.)(?:iov_len|nr|arg|acct_pages)$"),
        "relations": ("<", "<=", ">", ">=", "==", "!="),
        "renderer": None,
    },
)


def match_capability(field_ref: str | None) -> dict[str, Any] | None:
    if not field_ref:
        return None
    for capability in _CAPABILITIES:
        if capability["pattern"].search(field_ref):
            return {
                "name": capability["name"],
                "relations": list(capability["relations"]),
                "renderer": capability["renderer"],
                "match_reason": "field_name_shape",
            }
    return None
