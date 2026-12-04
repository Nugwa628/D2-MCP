"""
Reading Diablo II: Resurrected's JSON files (data/global/ui/layouts/*.json, data/hd/items/items.json, uniques.json,
sets.json, missiles.json, monsters.json, data/local/lng/strings/*.json) from the D2R sources in d2moo.d2r_codebases.

D2R's JSON isn't strict: the layouts carry // comments and trailing commas, so they're cleaned before parsing.
summary() outlines a file (for a layout, its widget tree of type and name); find() returns the part a key names:
an entry of a list of one-key objects (items.json's "hax"), a widget by name anywhere in a layout, a strings
entry by Key, or a dotted path ("fields.rect").
"""

from __future__ import annotations

import json
import re
from typing import Any

MAX_CHARS = 9000


def _strip(text: str) -> str:
    """Drops // and /* */ comments outside strings, and trailing commas, so json can parse it."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def parse(text: str) -> Any:
    text = text.lstrip("﻿")
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(_strip(text))


def _dump(value: Any) -> str:
    text = json.dumps(value, indent=1, ensure_ascii=False)
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + f"\n... [cut: {len(text):,} characters in all]"


def _tree(node: Any, depth: int, lines: list[str], limit: int = 150) -> None:
    if not isinstance(node, dict) or len(lines) >= limit:
        return
    label = " ".join(f"{k}={node[k]}" for k in ("type", "name") if isinstance(node.get(k), str))
    if label:
        lines.append("  " * depth + label)
    for child in node.get("children") or []:
        _tree(child, depth + 1, lines, limit)


def summary(data: Any) -> str:
    if isinstance(data, dict) and "children" in data:
        lines: list[str] = []
        _tree(data, 0, lines)
        fields = ", ".join(sorted((data.get("fields") or {}).keys()))
        return ("UI layout widget tree (type name), children indented:\n" + "\n".join(lines)
                + (f"\n\nTop widget's fields: {fields}" if fields else "")
                + "\n\nPass key=<widget name> for one widget's fields and children.")
    if isinstance(data, list):
        keys = []
        for e in data:
            if isinstance(e, dict):
                keys.append(e.get("Key") or e.get("key") or (next(iter(e)) if len(e) == 1 else str(e.get("id", "?"))))
        sample = ", ".join(map(str, keys[:60]))
        return (f"A list of {len(data)} entries. Keys: {sample}{' ...' if len(keys) > 60 else ''}\n\n"
                f"First entry:\n{_dump(data[0]) if data else '(empty)'}\n\nPass key=<one of them> for its entry.")
    if isinstance(data, dict) and len(json.dumps(data)) <= MAX_CHARS:
        return _dump(data)
    if isinstance(data, dict):
        return f"An object with keys: {', '.join(map(str, list(data)[:120]))}\n\nPass key=<key or dotted.path>."
    return _dump(data)


def _by_name(node: Any, want: str) -> Any:
    if isinstance(node, dict):
        if str(node.get("name", "")).lower() == want:
            return node
        for v in node.values():
            hit = _by_name(v, want)
            if hit is not None:
                return hit
    elif isinstance(node, list):
        for v in node:
            hit = _by_name(v, want)
            if hit is not None:
                return hit
    return None


def find(data: Any, key: str) -> Any:
    """The part of the file the key names, or None."""
    want = key.strip().lower()
    if isinstance(data, list):
        for e in data:
            if isinstance(e, dict):
                low = {str(k).lower(): k for k in e}
                if want in low and len(e) == 1:
                    return e
                if str(e.get("Key", e.get("key", ""))).lower() == want:
                    return e
    node: Any = data
    for part in key.strip().split("."):
        if isinstance(node, dict):
            match = next((k for k in node if str(k).lower() == part.lower()), None)
            if match is None:
                node = None
                break
            node = node[match]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            node = None
            break
    if node is not None:
        return node
    return _by_name(data, want)


def render(found: Any) -> str:
    return _dump(found)
