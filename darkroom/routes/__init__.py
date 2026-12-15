"""Unified route table.

Every HTTP API route lives in exactly one domain module.  ``http_api.py`` only
handles transport/static files and iterates :data:`ROUTE_HANDLERS`; it must not
grow new route blocks again.

Add a new endpoint in the corresponding module under ``darkroom/routes/`` and
update ``docs/API.md`` via ``python tools/check_api_docs.py --write``.
"""

from __future__ import annotations

from . import assets, core, drama, publish, shorts, voice

# Order is only relevant for overlapping patterns.  Domains own disjoint
# prefixes, so the primary ordering is for readability / debugging.
ROUTE_TABLE: tuple[tuple[str, object], ...] = (
    ("core", core.handle),
    ("shorts", shorts.handle),
    ("publish", publish.handle),
    ("assets", assets.handle),
    ("drama", drama.handle),
    ("voice", voice.handle),
)

ROUTE_HANDLERS = tuple(handler for _name, handler in ROUTE_TABLE)
