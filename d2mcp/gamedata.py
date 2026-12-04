"""
Diablo II's data tables (data/global/excel/*.txt), one folder per game version in <data dir>/gamedata/<version>/,
plus each patch's own patch.txt (Blizzard's version history) when you have it, all listed in manifest.json.

Nothing here ships or downloads Blizzard's files. The tables come from your own game:

    python -m d2mcp.tables import 1.13c /path/to/tables      # a folder of .txt files (or a .zip of them)
    python -m d2mcp.tables import 1.13c /path/to/patch_d2.mpq  # read straight from an MPQ (mpq.py)
    python -m d2mcp.tables d2r                                # Resurrected, from a clone of blizzhackers/d2data

Resurrected's current tables (D2R_VERSIONS) are converted from blizzhackers/d2data, cloned by you into
<data dir>/repos/d2data. A host can also add a mod's tables read live from a git clone (add_live_version).
"""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .config import DATA_DIR
from .mpq import MPQ

log = logging.getLogger(__name__)

DATA = DATA_DIR / "gamedata"
DEFAULT_VERSION = "1.13d"

# Resurrected, from blizzhackers/d2data (git clone into <data dir>/repos/d2data; JSON extracted from the D2R CASC).
D2DATA = DATA_DIR / "repos" / "d2data" / "json"
D2R_VERSIONS = {
    "d2r": {
        "dir": D2DATA,
        "source": "https://github.com/blizzhackers/d2data",
        "note": (
            "Resurrected's current tables (3.x, Reign of the Warlock: Warlock class, desecrated zones, sunder charms) "
            "from blizzhackers/d2data, extracted from the game's CASC. Not vanilla LoD."
        ),
    },
    "d2r-base": {
        "dir": D2DATA / "base",
        "source": "https://github.com/blizzhackers/d2data/tree/master/json/base",
        "note": (
            "Resurrected's data/global/excel/base tables from blizzhackers/d2data: the game without Reign of the "
            "Warlock's content (no Warlock skills, heralds, desecrated treasure classes, crafted sunder charms or "
            "their uniques). charstats still lists the Warlock."
        ),
    },
}
NOTES = "patch.txt"

# Mods read live from a git clone of their repo rather than built into <data dir>/gamedata: the tables as the mod
# ships them right now. The clone is pulled at most every LIVE_PULL_SECONDS when one of its tables is read.
# Empty by default: a host adds its own with add_live_version before gamedata.load().
LIVE_VERSIONS: dict[str, dict] = {}
LIVE_PULL_SECONDS = 600

# The LoD tables by name, for reading an MPQ that has no (listfile).
TABLE_NAMES = (
    "Aiparms", "Arena", "armor", "ArmType", "automagic", "AutoMap", "belts", "bodylocs", "books", "charstats",
    "CharTemplate", "colors", "compcode", "Composit", "cubemain", "cubemod", "cubetype", "difficultylevels",
    "ElemTypes", "events", "experience", "gamble", "gems", "hiredesc", "hireling", "HitClass", "HorCubeEx",
    "inventory", "itemratio", "ItemStatCost", "ItemTypes", "Levels", "lowqualityitems", "LvlMaze", "LvlPrest",
    "LvlSub", "LvlTypes", "LvlWarp", "MagicPrefix", "MagicSuffix", "misc", "misscalc", "Missiles", "monai",
    "monequip", "MonItemPercent", "monlvl", "MonMode", "MonName", "monplace", "monpreset", "monprop", "monseq",
    "monsounds", "monstats", "monstats2", "MonType", "monumod", "npc", "objects", "objgroup", "ObjMode", "ObjType",
    "Overlay", "pettype", "PlayerClass", "PlrMode", "PlrType", "Properties", "qualityitems", "RarePrefix",
    "RareSuffix", "Runes", "SetItems", "sets", "shrines", "skillcalc", "skilldesc", "skills", "SoundEnviron",
    "Sounds", "states", "StorePage", "SuperUniques", "TreasureClass", "TreasureClassEx", "UniqueAppellation",
    "UniqueItems", "UniquePrefix", "UniqueSuffix", "UniqueTitle", "WeaponClass", "weapons",
)


def add_live_version(name: str, repo: Path, excel: str, source: str, note: str) -> None:
    """Register a mod whose tables are read live from a git clone you keep: repo is the clone's folder, excel the
    path of its tables inside it (e.g. 'data/global/excel'), source and note what the tools say about it. Call it
    before gamedata.load()."""
    LIVE_VERSIONS[name] = {"repo": Path(repo), "excel": excel, "source": source, "note": note}


def zip_tables(blob: bytes) -> dict[str, bytes]:
    z = zipfile.ZipFile(io.BytesIO(blob))
    return {
        Path(i.filename).name: z.read(i)
        for i in z.infolist()
        # The 1.09 pack also carries 1.08 copies of a few tables (monstats108.txt); keep one version per folder.
        if i.filename.lower().endswith(".txt") and not re.search(r"\d{3}\.txt$", i.filename)
    }


def _mpq_tables(blob: bytes) -> dict[str, bytes]:
    """The tables in an MPQ (patch_d2.mpq, d2exp.mpq, d2data.mpq), plus patch.txt when it has one."""
    m = MPQ(blob)
    listed = [n for n in (m.read("(listfile)") or b"").decode("latin-1").split() if n.lower().endswith(".txt")]
    files: dict[str, bytes] = {}
    seen = set()
    # MPQ names ignore case, so the listfile's spelling and ours find the same file: keep the first.
    for name in [*listed, *("data\\global\\excel\\" + n + ".txt" for n in TABLE_NAMES), NOTES]:
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        data = m.read(name)
        if data is not None:
            files[name.replace("/", "\\").rsplit("\\", 1)[-1]] = data
    return files


def import_version(version: str, source: Path, note: str = "") -> int:
    """Add (or replace) one version's tables from your own files: a folder of .txt tables, a .zip of them, or an
    MPQ. Writes <data dir>/gamedata/<version>/ and updates manifest.json. Returns how many tables it found."""
    source = Path(source).expanduser()
    if source.is_dir():
        files = {f.name: f.read_bytes() for f in sorted(source.iterdir()) if f.suffix.lower() == ".txt"}
    elif source.suffix.lower() == ".zip":
        files = zip_tables(source.read_bytes())
    else:
        files = _mpq_tables(source.read_bytes())
    if not any(n != NOTES for n in files):
        raise ValueError(f"No .txt tables found in {source}.")
    out = DATA / version
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.txt"):
        old.unlink()
    for name, data in files.items():
        (out / name).write_bytes(data)
    path = DATA / "manifest.json"
    manifest = json.loads(path.read_text()) if path.exists() else {}
    tables = sorted(n for n in files if n != NOTES)
    manifest[version] = {"source": f"imported from {source.name}", "tables": tables, "missing": [], "delta_only": []}
    if note:
        manifest[version]["note"] = note
    # What each LoD version lacks that another has (Resurrected's are kept apart).
    lod = [v for v in manifest if v not in D2R_VERSIONS]
    everything = list({n.lower(): n for v in reversed(lod) for n in manifest[v]["tables"]}.values())
    for v in lod:
        have = {t.lower() for t in manifest[v]["tables"]}
        manifest[v]["missing"] = sorted((n for n in everything if n.lower() not in have), key=str.lower)
    path.write_text(json.dumps(manifest, indent=1))
    log.info("%s: %d tables", version, len(tables))
    return len(tables)


def _json_table(rows: dict) -> bytes:
    """A d2data JSON table back as tab-separated text. d2data drops empty cells, so each new column goes in after
    the one before it in the row that has it, which keeps the original column order."""
    columns: list[str] = []
    for row in rows.values():
        prev = None
        for key in row:
            if key == "lineNumber":
                continue
            if key not in columns:
                columns.insert(columns.index(prev) + 1 if prev else len(columns), key)
            prev = key
    lines = ["\t".join(columns)] + [
        "\t".join(str(r.get(c, "")).replace("\t", " ").replace("\n", " ") for c in columns) for r in rows.values()
    ]
    return "\n".join(lines).encode("latin-1", "replace")


def build_d2r() -> None:
    """Add Resurrected's tables from blizzhackers/d2data (cloned in <data dir>/repos/d2data, extracted from the D2R
    CASC) to <data dir>/gamedata/ as two more versions, and record them in manifest.json."""
    manifest = json.loads((DATA / "manifest.json").read_text()) if (DATA / "manifest.json").exists() else {}
    tables: dict[str, list[str]] = {}
    for ver, src in D2R_VERSIONS.items():
        out = DATA / ver
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob("*.txt"):
            old.unlink()
        names = []
        for f in sorted(src["dir"].glob("*.json")):
            if f.name.startswith("localestrings-"):
                continue
            rows = json.loads(f.read_text(encoding="utf-8"))
            if f.name == "allstrings-eng.json":
                # The English string table: key to text, for the names that items and skills point at.
                rows = {k: {"Key": k, "Text": v} for k, v in rows.items() if isinstance(v, str)}
                name = "strings-eng.txt"
            elif isinstance(rows, dict) and rows and all(isinstance(r, dict) for r in rows.values()):
                name = f.stem + ".txt"
            else:
                continue  # d2data's own derived lists (breakpoints, name pools), not game tables
            (out / name).write_bytes(_json_table(rows))
            names.append(name)
        tables[ver] = names
        manifest[ver] = {"source": src["source"], "tables": names, "missing": [], "delta_only": [], "note": src["note"]}
    for ver in D2R_VERSIONS:
        other = {n for v in D2R_VERSIONS if v != ver for n in tables[v]}
        manifest[ver]["missing"] = sorted(other - set(tables[ver]))
        log.info("%s: %d tables", ver, len(tables[ver]))
    (DATA / "manifest.json").write_text(json.dumps(manifest, indent=1))


# ----------------------------------------------------------------------
# Reading
# ----------------------------------------------------------------------


@dataclass
class Table:
    name: str
    columns: list[str]
    rows: list[list[str]]

    def label(self, i: int) -> str:
        """A row's name: its first non-empty cell (most tables lead with a name or code)."""
        return next((c for c in self.rows[i] if c.strip()), f"#{i}")


@dataclass
class GameData:
    manifest: dict = field(default_factory=dict)
    _cache: dict[tuple[str, str], Table] = field(default_factory=dict)

    _pulled: dict[str, float] = field(default_factory=dict)

    def load(self) -> bool:
        path = DATA / "manifest.json"
        self.manifest = json.loads(path.read_text()) if path.exists() else {}
        self._cache.clear()
        for ver, src in LIVE_VERSIONS.items():
            self._load_live(ver, src)
        return bool(self.manifest)

    def _load_live(self, ver: str, src: dict) -> None:
        folder = src["repo"] / src["excel"]
        if not folder.is_dir():
            return
        tables = sorted(f.name for f in folder.glob("*.txt"))
        self.manifest[ver] = {"source": src["source"], "tables": tables, "missing": [], "delta_only": [],
                              "note": src["note"], "live": True}

    def _refresh_live(self, ver: str) -> None:
        """Pull a live mod's clone when it's been a while, and forget its cached tables if it moved."""
        import subprocess
        import time

        src = LIVE_VERSIONS[ver]
        now = time.monotonic()
        if now - self._pulled.get(ver, -LIVE_PULL_SECONDS) < LIVE_PULL_SECONDS:
            return
        self._pulled[ver] = now
        try:
            before = subprocess.run(["git", "-C", str(src["repo"]), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10).stdout
            subprocess.run(["git", "-C", str(src["repo"]), "pull", "-q", "--ff-only"], capture_output=True, timeout=30)
            after = subprocess.run(["git", "-C", str(src["repo"]), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("Couldn't update %s's tables: %s", ver, e)
            return
        if before != after:
            log.info("%s's tables moved to %s", ver, after.strip()[:7])
            self._load_live(ver, src)
            for key in [k for k in self._cache if k[0] == ver]:
                del self._cache[key]

    @property
    def versions(self) -> list[str]:
        return list(self.manifest)

    def file_name(self, version: str, file: str) -> str | None:
        want = file.lower().removesuffix(".txt") + ".txt"
        return next((t for t in self.manifest[version]["tables"] if t.lower() == want), None)

    def table(self, version: str, file: str) -> Table | None:
        if version in LIVE_VERSIONS:
            self._refresh_live(version)
        name = self.file_name(version, file)
        if name is None:
            return None
        key = (version, name)
        if key not in self._cache:
            folder = LIVE_VERSIONS[version]["repo"] / LIVE_VERSIONS[version]["excel"] if version in LIVE_VERSIONS else DATA / version
            lines = (folder / name).read_bytes().decode("latin-1").splitlines()
            rows = [l.split("\t") for l in lines[1:] if l.strip()]
            self._cache[key] = Table(name, lines[0].split("\t") if lines else [], rows)
        return self._cache[key]

    def notes(self, version: str) -> list[str]:
        p = DATA / version / NOTES
        return p.read_bytes().decode("latin-1").splitlines() if p.exists() else []

    def missing_note(self, version: str, file: str) -> str:
        """Why a table isn't here for a version, and where it is."""
        has = [v for v in self.versions if self.file_name(v, file)]
        why = (
            "it shipped only as a delta in Blizzard's patch, which isn't decoded yet"
            if any(file.lower().removesuffix(".txt") + ".txt" == d.lower() for d in self.manifest[version]["delta_only"])
            else "it isn't in this version's data"
        )
        return f"{file} isn't available for {version}: {why}." + (
            f" It's here for {', '.join(has)}." if has else ""
        )


gamedata = GameData()
