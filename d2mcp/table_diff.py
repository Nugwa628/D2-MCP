"""
Diff one data table (gamedata.py's .txt tables) between two versions, row by row on the table's natural key.

Rows are matched by a key column (code, name, index, skill, Id...; the first that's nearly unique), never by
position, so inserted rows don't make every later row look changed. Columns are matched case-insensitively.
Used by the diff_tables tool.
"""

from __future__ import annotations

from .gamedata import Table

# Key columns to try, in order (case-insensitive). The first one that's nearly unique in a table is its key.
KEY_CANDIDATES = (
    "code", "name", "index", "skill", "id", "class", "stat", "treasure class", "set", "description", "level",
)
UNIQUE_ENOUGH = 0.9
SEPARATORS = {"expansion"}  # LoD's marker rows between classic and expansion entries
MAX_CHARS = 40_000
CELL_CHARS = 120


def _columns(t: Table) -> list[str]:
    """Header names made unique (a repeated header gets ' #2'...), as written."""
    seen: dict[str, int] = {}
    out = []
    for c in t.columns:
        k = c.strip().lower()
        seen[k] = seen.get(k, 0) + 1
        out.append(c.strip() if seen[k] == 1 else f"{c.strip()} #{seen[k]}")
    return out


def _real_rows(t: Table) -> list[list[str]]:
    """Rows without the blank lines and 'Expansion' separators."""
    rows = []
    for r in t.rows:
        filled = [x for x in r if x.strip()]
        if not filled:
            continue
        if len(filled) == 1 and filled[0].strip().lower() in SEPARATORS:
            continue
        rows.append(r)
    return rows


def pick_key(t: Table, rows: list[list[str]], want: str | None = None) -> int:
    """The index of the key column: want if given (raises ValueError if missing), else the first candidate that's
    nearly unique, else column 0."""
    cols = [c.lower() for c in _columns(t)]
    if want:
        w = want.strip().lower()
        if w not in cols:
            raise ValueError(f"{t.name} has no column '{want}'. Its first columns: {', '.join(t.columns[:12])}.")
        return cols.index(w)
    # The most nearly unique candidate wins (UniqueItems' index over its repeated base codes); ties go by order.
    best, best_ratio = 0, 0.0
    for cand in KEY_CANDIDATES:
        if cand not in cols:
            continue
        i = cols.index(cand)
        vals = [r[i].strip().lower() for r in rows if i < len(r) and r[i].strip()]
        if not vals or len(vals) < 0.8 * len(rows):
            continue
        ratio = len(set(vals)) / len(vals)
        if ratio >= UNIQUE_ENOUGH and ratio > best_ratio:
            best, best_ratio = i, ratio
    return best


def _keyed(rows: list[list[str]], k: int) -> dict[str, list[str]]:
    """Rows by key, in order; a repeated key gets ' #2', ' #3'... in the order it appears, a blank one '(blank)'."""
    out: dict[str, list[str]] = {}
    seen: dict[str, int] = {}
    for r in rows:
        key = (r[k].strip() if k < len(r) else "") or "(blank)"
        seen[key.lower()] = seen.get(key.lower(), 0) + 1
        n = seen[key.lower()]
        out[key if n == 1 else f"{key} #{n}"] = r
    return out


def _cell(x: str) -> str:
    x = x.strip()
    if not x:
        return "(empty)"
    return x if len(x) <= CELL_CHARS else x[:CELL_CHARS] + "..."


def diff(old: Table, new: Table, old_label: str, new_label: str, key_column: str | None = None,
         filter: str | None = None) -> str:
    """A text report of what changed from old to new."""
    old_rows, new_rows = _real_rows(old), _real_rows(new)
    ko = pick_key(old, old_rows, key_column)
    kn = pick_key(new, new_rows, key_column)
    ocols, ncols = _columns(old), _columns(new)
    olow = {c.lower(): i for i, c in enumerate(ocols)}
    nlow = {c.lower(): i for i, c in enumerate(ncols)}
    common = [c for c in ncols if c.lower() in olow]
    added_cols = [c for c in ncols if c.lower() not in olow]
    removed_cols = [c for c in ocols if c.lower() not in nlow]

    a, b = _keyed(old_rows, ko), _keyed(new_rows, kn)
    f = (filter or "").strip().lower()
    keep = (lambda key: f in key.lower()) if f else (lambda key: True)
    a_low = {k.lower(): k for k in a}
    b_low = {k.lower(): k for k in b}
    added = [k for k in b if k.lower() not in a_low and keep(k)]
    removed = [k for k in a if k.lower() not in b_low and keep(k)]

    def get(row: list[str], i: int) -> str:
        return row[i] if i < len(row) else ""

    changed: list[tuple[str, list[str]]] = []
    for key, nrow in b.items():
        okey = a_low.get(key.lower())
        if okey is None or not keep(key):
            continue
        orow = a[okey]
        cells = []
        for c in common:
            x, y = get(orow, olow[c.lower()]).strip(), get(nrow, nlow[c.lower()]).strip()
            if x != y and {x, y} != {"", "0"}:  # the game reads a blank cell as 0
                cells.append(f"{c}: {_cell(x)} → {_cell(y)}")
        # Values in columns that only one side has are covered by the column lists; show them only for new rows.
        if cells:
            changed.append((key, cells))

    key_note = ocols[ko] if ocols[ko].lower() == ncols[kn].lower() else f"{ocols[ko]} ({old_label}) / {ncols[kn]} ({new_label})"
    head = [
        f"{new.name}: {old_label} → {new_label}, rows matched on '{key_note}'"
        + (f", keys containing '{filter}'" if f else "")
        + f". {old_label}: {len(old_rows)} rows, {new_label}: {len(new_rows)} rows.",
        f"Summary: {len(added)} rows added, {len(removed)} removed, {len(changed)} changed; "
        f"{len(added_cols)} columns added, {len(removed_cols)} removed. A blank cell and 0 count as the same.",
    ]
    if ocols[ko].lower() != ncols[kn].lower() and not key_column:
        head.append(
            "[The key column differs between the versions, so the table's layout changed and rows may not line up; "
            "pass key_column to match on one column both have.]"
        )
    if added_cols:
        head.append(f"Columns added in {new_label}: {', '.join(added_cols)}")
    if removed_cols:
        head.append(f"Columns removed in {new_label}: {', '.join(removed_cols)}")
    body = []
    if added:
        body.append(f"\n## Rows added in {new_label}")
        for k in added:
            r = b[k]
            filled = [f"{c}={_cell(get(r, i))}" for i, c in enumerate(ncols) if get(r, i).strip() and i != kn][:12]
            body.append(f"+ {k}: {'; '.join(filled)}")
    if removed:
        body.append(f"\n## Rows removed in {new_label}")
        body += [f"- {k}" for k in removed]
    if changed:
        body.append("\n## Changed rows (only the cells that changed, old → new)")
        for k, cells in changed:
            body.append(f"{k}\n  " + "\n  ".join(cells))
    if not (added or removed or changed or added_cols or removed_cols):
        body.append("\nNo differences" + (" in the rows matching the filter." if f else "."))

    text = "\n".join(head + body)
    if len(text) > MAX_CHARS:
        cut = text.rfind("\n", 0, MAX_CHARS)
        text = text[:cut] + (
            f"\n\n[Truncated at about {MAX_CHARS // 1000} KB. Narrow it with filter (a piece of the row key, e.g. a "
            "name or code), or read single rows with read_game_data version='all'.]"
        )
    return text
