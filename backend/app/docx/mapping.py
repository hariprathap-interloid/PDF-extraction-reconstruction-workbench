"""Template mapping: which extracted text is API data.

The mapping (``data/<id>/mapping.json``, user input) names fields and lists the
text elements that hold each one in the PDF. The Word export then writes those
runs as content controls tagged with the field key, so a backend can find and
fill them; a ``table_row`` field marks one table row as the row to repeat per
array item (row tag = key, cell tags = ``key.column``).

``api_json`` describes the contract: every field with its tag, position and the
PDF's text as the example value, an example payload and a JSON Schema.
"""

from __future__ import annotations

from collections import defaultdict

from ..schemas import Limitation, Mapping, MappingField, TemplateApi, TemplateField
from .model import DocModel, Table, iter_paragraphs

SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"


def column_tag(field: str, column: str) -> str:
    return f"{field}.{column}"


def element_tags(mapping: Mapping | None) -> dict[str, str]:
    """element id -> content control tag."""
    out: dict[str, str] = {}
    for f in mapping.fields if mapping else []:
        if f.type == "text":
            out.update({e: f.key for e in f.element_ids})
        else:
            for c in f.columns:
                out.update({e: column_tag(f.key, c.key) for e in c.element_ids})
    return out


def field_labels(mapping: Mapping | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in mapping.fields if mapping else []:
        out[f.key] = f.label or f.key
        for c in f.columns:
            out[column_tag(f.key, c.key)] = f"{f.label or f.key}: {c.label or c.key}"
    return out


def validate(mapping: Mapping, data: dict) -> list[str]:
    """Problems that make the mapping unusable (the PUT is refused with them)."""
    errors: list[str] = []
    text_ids = {e["id"] for e in data["elements"] if e["type"] == "text"}
    all_ids = {e["id"] for e in data["elements"]}
    keys: set[str] = set()
    owner: dict[str, str] = {}

    def use(eid: str, where: str) -> None:
        if eid in owner:
            errors.append(f"element {eid} is in both '{owner[eid]}' and '{where}'")
        owner[eid] = where
        if eid in all_ids and eid not in text_ids:
            errors.append(f"'{where}': element {eid} is not text")

    for f in mapping.fields:
        if f.key in keys:
            errors.append(f"duplicate field key '{f.key}'")
        keys.add(f.key)
        if f.type == "text":
            if not f.element_ids:
                errors.append(f"'{f.key}': select at least one text element")
            if f.columns:
                errors.append(f"'{f.key}': a text field has no columns")
            for e in f.element_ids:
                use(e, f.key)
        else:
            if f.element_ids:
                errors.append(f"'{f.key}': a table row field lists its elements per column")
            for e in f.drop_element_ids:
                use(e, f"{f.key} (other PDF rows)")
            if not f.columns:
                errors.append(f"'{f.key}': add at least one column")
            ckeys: set[str] = set()
            for c in f.columns:
                if c.key in ckeys:
                    errors.append(f"'{f.key}': duplicate column key '{c.key}'")
                ckeys.add(c.key)
                if not c.element_ids:
                    errors.append(f"'{f.key}.{c.key}': select at least one text element")
                for e in c.element_ids:
                    use(e, column_tag(f.key, c.key))
    return errors


def missing_ids(f: MappingField, data: dict) -> list[str]:
    """Element ids of the field that this extraction does not have (re-extracted since)."""
    ids = {e["id"] for e in data["elements"]}
    return [e for e in [*f.element_ids, *(x for c in f.columns for x in c.element_ids), *f.drop_element_ids] if e not in ids]


def drop_tag(field: str) -> str:
    """Tag of a row holding the PDF's own sample data for a table_row field (removed when filling)."""
    return f"{field}:pdf-row"


def _tables(blocks):
    for b in blocks:
        if isinstance(b, Table):
            yield b
            for row in b.rows:
                for cell in row:
                    yield from _tables(cell.blocks)


def apply_row_tags(model: DocModel, mapping: Mapping | None) -> list[Limitation]:
    """Mark the table row that holds a table_row field's columns as its repeating row."""
    limitations: list[Limitation] = []
    rows: dict[str, list[tuple[Table, int]]] = defaultdict(list)
    drops = {e: f.key for f in (mapping.fields if mapping else []) for e in f.drop_element_ids}
    dropped: dict[str, list[tuple[Table, int]]] = defaultdict(list)
    for s in model.sections:
        for t in _tables([*s.blocks, *(s.header or []), *(s.footer or [])]):
            for ri, row in enumerate(t.rows):
                runs = [r for cell in row for p in iter_paragraphs(cell.blocks) for r in p.runs]
                found = {r.tag.split(".", 1)[0] for r in runs if r.tag and "." in r.tag}
                for key in found:
                    rows[key].append((t, ri))
                for key in {drops[i.split("#")[0]] for r in runs for i in r.source_ids if i.split("#")[0] in drops}:
                    dropped[key].append((t, ri))
    for f in mapping.fields if mapping else []:
        if f.type != "table_row":
            continue
        # the innermost row holding the columns (a layout table can contain the real one)
        hits = rows.get(f.key, [])
        inner = [h for h in hits if not any(o is not h and _contains(h[0].rows[h[1]], o[0]) for o in hits)]
        if not inner:
            limitations.append(
                Limitation(scope=f"field:{f.key}", category="template", message=f"Field '{f.key}': its columns are not inside a table row, so there is no row to repeat; the cells are tagged only.")
            )
            continue
        t, ri = inner[0]
        t.row_tags[ri] = f.key
        # the PDF's other sample rows: innermost rows only, never the repeating row itself
        hits = dropped.get(f.key, [])
        for h in hits:
            dt, dri = h
            if (dt is t and dri == ri) or any(o is not h and _contains(dt.rows[dri], o[0]) for o in hits):
                continue
            dt.row_tags.setdefault(dri, drop_tag(f.key))
        if len(inner) > 1:
            limitations.append(
                Limitation(scope=f"field:{f.key}", category="template", message=f"Field '{f.key}': its columns span {len(inner)} table rows; only the first is the repeating row.")
            )
    return limitations


def _contains(row, table: Table) -> bool:
    return any(table is t for cell in row for t in _tables(cell.blocks))


def _text_of(ids: list[str], by_id: dict[str, dict]) -> str:
    els = sorted((by_id[i] for i in ids if i in by_id), key=lambda e: (e["page"], round(e["bbox"][1], 1), e["bbox"][0]))
    return " ".join(str(e["properties"]["text"]["value"]).strip() for e in els).strip()


def _where(ids: list[str], by_id: dict[str, dict]) -> tuple[list[int], tuple | None]:
    els = [by_id[i] for i in ids if i in by_id]
    if not els:
        return [], None
    pages = sorted({e["page"] for e in els})
    first = [e["bbox"] for e in els if e["page"] == pages[0]]
    return pages, (min(b[0] for b in first), min(b[1] for b in first), max(b[2] for b in first), max(b[3] for b in first))


FILL_NOTES = [
    "Each text field is a content control (w:sdt) whose w:sdtPr/w:tag is the field's tag; it can occur in word/document.xml and in header/footer parts, and more than once.",
    "To fill one: keep the first run's w:rPr, remove its w:spacing (it was fitted to the PDF's text, not to the new value), put the value in that run and remove the other runs in w:sdtContent.",
    "A control around whole paragraphs (w:sdtContent holds w:p): put the value in its first paragraph and remove the others, or write one paragraph per line of the value.",
    "A table_row field: the w:sdt tagged with the field key wraps one w:tr. Copy that row once per array item, fill the cell controls tagged '<field>.<column>' in each copy, then remove the original row.",
    "Word lays the document out when it is opened or converted: paragraphs rewrap, rows and cells grow, pages are added, headers and footers repeat and page numbers update.",
    "Values are plain text. Totals and other derived values should be computed by the API.",
    "Fields bound to paths of the API response (path, format) can be filled by the workbench itself: POST /api/pdf/{id}/docx/fill with the response as the JSON body.",
]


def api_json(mapping: Mapping, data: dict, controls: dict[str, int] | None, template_current: bool, template_file: str) -> TemplateApi:
    by_id = {e["id"]: e for e in data["elements"]}
    fields: list[TemplateField] = []
    payload: dict = {}
    props: dict = {}
    for f in mapping.fields:
        label = f.label or f.key
        if f.type == "text":
            ids = f.element_ids
            pages, bbox = _where(ids, by_id)
            example = _text_of(f.element_ids, by_id)
            cols = []
            props[f.key] = {"type": "string", "title": label, "examples": [example]}
            n = controls.get(f.key, 0) if controls is not None else None
        else:
            ids = [e for c in f.columns for e in c.element_ids]
            pages, bbox = _where(ids, by_id)
            example = {c.key: _text_of(c.element_ids, by_id) for c in f.columns}
            cols = [{"key": c.key, "label": c.label or c.key, "tag": column_tag(f.key, c.key), "path": c.path, "format": c.format, "example": example[c.key]} for c in f.columns]
            props[f.key] = {
                "type": "array",
                "title": label,
                "description": "One table row per item (the row tagged with the field key is repeated).",
                "items": {
                    "type": "object",
                    "properties": {c["key"]: {"type": "string", "title": c["label"], "examples": [c["example"]]} for c in cols},
                    "required": [c["key"] for c in cols],
                    "additionalProperties": False,
                },
            }
            example = [example]
            n = controls.get(f.key, 0) if controls is not None else None
        payload[f.key] = example
        fields.append(
            TemplateField(
                key=f.key, label=label, type=f.type, tag=f.key, path=f.path, format=f.format, pages=pages, bbox=bbox, element_ids=ids,
                example=example, columns=cols, missing_element_ids=missing_ids(f, data), controls=n,
            )
        )
    schema = {
        "$schema": SCHEMA_DRAFT,
        "title": f"{data.get('source_file') or 'document'} template data",
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }
    return TemplateApi(
        document_id=data.get("document_id", ""),
        source_file=data.get("source_file") or "",
        template_file=template_file,
        template_current=template_current,
        fields=fields,
        example_payload=payload,
        json_schema=schema,
        fill_notes=FILL_NOTES,
    )
