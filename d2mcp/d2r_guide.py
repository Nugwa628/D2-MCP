"""
The Phrozen Keep's Diablo II: Resurrected Data Guide (Reign of the Warlock edition): every D2R data file's
overview and what each column does. Read from a clone of github.com/ThePhrozenKeep/D2R-RotW-DataGuide in
<data dir>/repos/ (git pull there to update); its data/files/<file>.js hold the pages as JSON.
"""

from __future__ import annotations

import json
import re
from .config import DATA_DIR

REPO = DATA_DIR / "repos" / "D2R-RotW-DataGuide"
URL = "https://github.com/ThePhrozenKeep/D2R-RotW-DataGuide/blob/main/files/{}.html"
MAX_TABLE_ROWS = 40

_files: dict[str, dict] = {}


def _load() -> dict[str, dict]:
    if not _files:
        for f in sorted((REPO / "data" / "files").glob("*.js")):
            text = f.read_text(encoding="utf-8")
            _files[f.stem.lower()] = json.loads(text[text.index("=") + 1 :].strip().rstrip(";"))
    return _files


def _clean(text: str) -> str:
    """The guide's $!page#field!$ links as plain names, and its HTML as text."""
    text = re.sub(r"\$!([^#!]*)#?([^!]*)!\$", lambda m: " ".join(p for p in (m.group(1) and f"{m.group(1)}.txt", m.group(2)) if p), text)
    text = re.sub(r"<br\s*/?>", "\n", text)
    return re.sub(r"<[^>]+>", "", text).strip()


def _key(file: str) -> str:
    return file.strip().lower().removesuffix(".txt").removesuffix(".json")


def has(file: str) -> bool:
    return _key(file) in _load()


def url(file: str) -> str:
    return URL.format(_key(file))


def _names(field: dict) -> list[str]:
    alt = field.get("altNames") or field.get("altName") or []
    return [field["name"], *alt]


def _find(key: str, column: str) -> tuple[str, dict] | None:
    """The column's entry in the file, or in a file it appends (armor.txt's shared item columns)."""
    want = column.strip().lower()
    page = _load().get(key)
    if not page:
        return None
    for name in [key, *(f.lower() for f in page.get("appendFiles", []))]:
        for field in _load().get(name, {}).get("fields", []):
            names = [n.lower() for n in _names(field)]
            # Numbered columns (prop1, T1Code3) are documented once with the number stripped or as a pattern.
            if want in names or re.sub(r"\d+", "", want) in {re.sub(r"\d+", "", n) for n in names}:
                return name, field
    return None


def _render(field: dict) -> str:
    lines = [", ".join(_names(field))]
    t = field.get("type") or {}
    if t.get("type"):
        lines.append(f"type: {t['type']}" + (f", max length {t['dataLength']}" if t.get("dataLength") else ""))
    if field.get("description"):
        lines.append(_clean(field["description"]))
    if field.get("table"):
        rows = field["table"]
        lines += [" | ".join(_clean(str(c)) for c in r) for r in rows[: MAX_TABLE_ROWS + 1]]
        if len(rows) > MAX_TABLE_ROWS + 1:
            lines.append(f"...and {len(rows) - MAX_TABLE_ROWS - 1} more rows")
    if field.get("bittable"):
        lines += [f"bit {i} ({1 << i}): {_clean(b)}" for i, b in enumerate(field["bittable"])]
    ref = field.get("appendField")
    if ref:
        target = next((f for f in _load().get(ref["file"].lower(), {}).get("fields", []) if f["name"] == ref["field"]), None)
        if target:
            lines.append(f"\nValues ({ref['file']}.txt {ref['field']}):\n" + _render(target))
    return "\n".join(lines)


def column(file: str, column: str) -> str | None:
    """The guide's entry for a column, or None if the guide doesn't document it."""
    found = _find(_key(file), column)
    if not found:
        return None
    page, field = found
    where = f" (from {_load()[page]['title']}, which {_load()[_key(file)]['title']} appends)" if page != _key(file) else ""
    return f"url: {url(page)}{where}\n\n{_render(field)}"


def overview(file: str) -> str | None:
    """A file's overview and the columns the guide documents, each with the start of its description."""
    page = _load().get(_key(file))
    if not page:
        return None
    lines = [f"{page['title']} (D2R Data Guide)", f"url: {url(_key(file))}", "", _clean(page.get("overview", "")), ""]
    if page.get("appendFiles"):
        lines.append("Also uses the columns of: " + ", ".join(f"{f}.txt" for f in page["appendFiles"]) + "\n")
    for field in page.get("fields", []):
        desc = _clean(field.get("description", "")).split("\n")[0]
        lines.append(f"- {', '.join(_names(field))}: {desc[:160] + ('...' if len(desc) > 160 else '')}")
    return "\n".join(lines)


def files() -> list[str]:
    return sorted(p["title"] for p in _load().values() if p.get("title"))
