"""Mock GET API sources for the template mapping (sample data to fill a template with).

Every ``<id>.json`` in MOCK_DIR (``WORKBENCH_MOCK_DIR``, default ``backend/mocks/``) is a
source, with an optional ``<id>.schema.json`` next to it (JSON Schema: title, description).
Files are read on every request, so a new or edited mock needs no restart. Lookups go
through the listing only, so a source id can never point outside MOCK_DIR.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

MOCK_DIR = Path(os.environ.get("WORKBENCH_MOCK_DIR", Path(__file__).resolve().parent.parent / "mocks"))
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class UnknownSource(KeyError):
    pass


def _files() -> dict[str, dict[str, Path | None]]:
    found: dict[str, dict[str, Path | None]] = {}
    if not MOCK_DIR.is_dir():
        return found
    for path in sorted(MOCK_DIR.glob("*.json")):
        if path.name.endswith(".schema.json") or not _ID_RE.match(path.stem):
            continue
        schema = path.with_name(f"{path.stem}.schema.json")
        found[path.stem] = {"data": path, "schema": schema if schema.is_file() else None}
    return found


def _read(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def list_sources() -> list[dict[str, Any]]:
    out = []
    for sid, files in _files().items():
        title, description = re.sub(r"[_-]+", " ", sid).strip().capitalize(), f"mocks/{sid}.json"
        if files["schema"] is not None:
            try:
                schema = _read(files["schema"])
                title = schema.get("title") or title
                description = schema.get("description") or description
            except (OSError, ValueError):
                pass  # a broken schema must not hide its data
        out.append({"id": sid, "title": title, "description": description, "has_schema": files["schema"] is not None})
    return out


def load_data(source_id: str) -> Any:
    files = _files().get(source_id)
    if files is None:
        raise UnknownSource(source_id)
    return _read(files["data"])  # type: ignore[arg-type]


def load_schema(source_id: str) -> Any | None:
    files = _files().get(source_id)
    if files is None:
        raise UnknownSource(source_id)
    return _read(files["schema"]) if files["schema"] is not None else None
