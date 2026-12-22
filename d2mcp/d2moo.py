"""
Local, searchable copies of Diablo II source reconstructions:
- D2MOO (https://github.com/ThePhrozenKeep/D2MOO), the open reimplementation of 1.10f's game code.
- Redivivus (https://github.com/jaenster/redivivus), the whole of 1.14d reverse-engineered into C++ that builds
  and runs: game code plus client, renderers, sound, network, Storm and Fog.
- d2hausos (https://github.com/seperaGG/d2hausos), seperaGG's decompilation of every Diablo II 1.00 DLL and EXE, whose
  build matches the originals byte for byte (MIT).
- PvPGN (https://github.com/pvpgn/pvpgn-server), the open Battle.net and Diablo II realm server (bnetd, d2cs,
  d2dbs) that most Legacy private servers run on.
- d2-dedicated-server (https://github.com/jaenster/d2-dedicated-server), jaenster's headless game server (d2gs for
  1.06b to 1.14d, a native Linux 1.14d port), single-process realm (realmd) and game-traffic ingress, mostly in Zig.
- Iblis Codex (https://github.com/CaptainLegbreak/Iblis-Codex, MIT), Legbreak's C++ reconstruction of 1.14d
  Game.exe, which builds byte for byte.
- d2-114d-codex (https://github.com/Nugwa628/d2-114d-codex), 1.14d research that builds on Legbreak's
  Iblis Codex. The specs are CC BY 4.0 and the Ghidra tools are MIT.
- d2gamma (https://github.com/Nugwa628/d2gamma, MIT), a Rust reimplementation of Diablo II LoD 1.14d.
- d2history (https://github.com/seperaGG/d2history), unofficial patch notes for 1.01 to 1.09d from d2hausos.
- Diablo II: Resurrected modding (d2r_codebases, game="d2r"): D2RMM (olegbl/d2rmm, the mod manager: its ModAPI
  typings, docs and its notes on D2R's files), D2RMM's own mods (olegbl/d2rmm.mods, mod.js/mod.json only),
  D2R-vanilla (kainabel666/D2RVanillaFIles: unmodded 2.4-era data/global/ui/layouts, strings and data/hd items,
  uniques, sets, missiles and monsters JSON), D2R-howto (HighTechLowIQ/ModdingDiablo2Resurrected: guides and
  example mods such as new items with their HD graphics JSON), D2RL-plugins (eezstreet's D2RLoader plugins for 3.x)
  and D2R-SpriteEdit (eezstreet's .sprite importer/exporter: the sprite format in C#).
- d2rAI-toolkit (https://github.com/Nugwa628/d2rAI-toolkit, MIT), Resurrected engine, format and mechanics
  notes and Python modding tools. Art-heavy and research repos are cloned sparse where possible.

Each is a shallow clone in <data dir>/<name>_repo, updated daily and held in memory so the tools can search it,
find where symbols are defined, and read files by line. D2MOO's open pull requests (pending fixes and new code)
come along too, with their diffs, cached in <data dir>/d2moo_pulls.json. Needs git on the host (or falls back to
tarballs). A host can add its own sources: make more CodeBase objects and pass them to register().
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .config import DATA_DIR, USER_AGENT

log = logging.getLogger(__name__)

EXTENSIONS = {".c", ".cpp", ".h", ".hpp", ".inl", ".md", ".txt", ".cmake", ".json", ".ini", ".cfg", ".conf", ".in", ".lua", ".zig", ".zon", ".yaml", ".yml"}
SKIP_DIRS = {".git", "build", "out", "bin", "node_modules", ".vs", ".vscode"}
RELEASES = "RELEASES.md"  # the release notes, for a CodeBase with releases=True
MAX_FILE_SIZE = 2 * 1024 * 1024  # Redivivus's generated globals/D2Client.cpp is just over 1 MB
COMMIT_FILE = ".commit"
DIFF_TIMEOUT = 30  # seconds per git diff


def _local_commit(clone_dir: Path) -> str:
    """The commit of the copy on disk: from the tarball's marker file, or from the git clone."""
    marker = clone_dir / COMMIT_FILE
    if marker.exists():
        return marker.read_text().strip()
    git = clone_dir / ".git"
    if not (git / "HEAD").exists():
        return ""
    head = (git / "HEAD").read_text().strip()
    if head.startswith("ref: "):
        ref = git / head[5:]
        if ref.exists():
            return ref.read_text().strip()
        packed = git / "packed-refs"
        if packed.exists():
            for line in packed.read_text().splitlines():
                if line.endswith(" " + head[5:]):
                    return line.split()[0]
        return ""
    return head


@dataclass
class PullRequest:
    number: int
    title: str
    author: str
    updated: str  # ISO date
    draft: bool
    body: str
    url: str
    files: list[dict]  # {"path", "status", "additions", "deletions", "patch"}

    @property
    def paths(self) -> list[str]:
        return [f["path"] for f in self.files]


@dataclass
class Hit:
    path: str
    line: int  # 1-based
    text: str
    kind: str = ""


async def _git(*args: str, cwd: Path | None = None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode(errors="replace").strip()


def _scope_pattern(pattern: str) -> re.Pattern[str]:
    """Translate a rooted sparse pattern to match files in the local copy."""
    if not pattern.startswith("/"):
        raise ValueError(f"CodeBase paths must start with '/': {pattern!r}")
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    parts = re.split(r"((?<=/)\*\*(?:/|$)|[*?])", pattern)
    body = "".join(wildcards.get(part, re.escape(part)) for part in parts)
    return re.compile("^" + body + ("" if pattern.endswith("/") else r"\Z"), re.DOTALL)


class CodeBase:
    def __init__(self, name: str, repo: str, low_priority: tuple[str, ...] = (), pulls: bool = False,
                 releases: bool = False, extensions: tuple[str, ...] = (), sparse: tuple[str, ...] = (),
                 game: str = "", note: str = "", versions: tuple[str, ...] = (), *,
                 paths: tuple[str, ...] = (), skip_dirs: set[str] = SKIP_DIRS, pin: str = "") -> None:
        """name: shown in logs and errors. repo: 'owner/name' on GitHub, or 'owner/name.wiki' for a repo's wiki.
        low_priority: path prefixes (third-party code, tooling) listed after the game code in results, with '*'
        that can span directories. pulls: also keep the open pull requests. releases: also keep the release
        notes, as the file RELEASES.md.
        extensions: file suffixes to load besides EXTENSIONS ('.ts', '.cs'...). sparse: git sparse-checkout
        patterns, so a repo full of art (sprites, textures) is cloned without its binaries: only matching files'
        blobs are fetched. game: 'd2r' marks a Diablo II: Resurrected source, which the tools label as such. note:
        a line the tools put above every result from it (its version, its author). versions: branches that each hold
        one patch's source ('v1.00', 'v1.01'...); their tips are fetched into the clone as origin/<branch> on every
        update, so version_diff can compare them. paths: limit both the sparse checkout and the index to rooted
        patterns ('/Source/' for a directory, '/docs/*.md' for its immediate files, '/specs/**/*.tsv' for files
        at any depth). These limits apply to unpacked tarballs too. Giving both paths and sparse raises
        ValueError. skip_dirs: directory names to omit anywhere in the index, defaulting to SKIP_DIRS. A source
        can override it to keep files such as Rust's src/bin/. pin: a full commit id to serve instead of the
        repo's latest commit, so nothing new in the repo reaches the tools until someone reviews it and moves the
        pin. The environment variable D2MCP_UNPIN=1 makes every source follow its latest commit again."""
        if paths and sparse:
            raise ValueError("Give either paths or sparse to CodeBase, not both.")
        self.name = name
        self.extensions = EXTENSIONS | {e.lower() for e in extensions}
        self.sparse = paths or sparse
        self._scope_patterns = tuple(_scope_pattern(pattern) for pattern in paths)
        self.skip_dirs = frozenset(skip_dirs)
        self.game = game
        self.note = note
        self.wiki = repo.endswith(".wiki")
        self.repo_url = f"https://github.com/{repo}.git"
        self.web_url = f"https://github.com/{repo.removesuffix('.wiki')}" + ("/wiki" if self.wiki else "")
        # Used instead of git when it isn't installed.
        self.api_url = f"https://api.github.com/repos/{repo}/commits/HEAD"
        self.tarball_url = f"https://codeload.github.com/{repo}/tar.gz"
        self.clone_dir = DATA_DIR / f"{name.lower()}_repo"
        self.low_priority = low_priority
        self.files: dict[str, list[str]] = {}  # repo-relative path -> lines
        self.commit = ""
        self.repo = repo
        self.pin = "" if os.environ.get("D2MCP_UNPIN", "").strip() in ("1", "true", "yes") else pin.strip()
        if self.pin and not re.fullmatch(r"[0-9a-f]{40}", self.pin):
            raise ValueError(f"{name}: pin must be a full 40-character commit id")
        if self.pin:
            self.api_url = f"https://api.github.com/repos/{repo}/commits/{self.pin}"
        self.track_pulls = pulls
        self.pulls_file = DATA_DIR / f"{name.lower()}_pulls.json"
        self.pulls: list[PullRequest] = []
        self.track_releases = releases
        self.releases_file = DATA_DIR / f"{name.lower()}_releases.md"
        self.versions = versions

    @property
    def ready(self) -> bool:
        return bool(self.files)

    async def sync(self) -> None:
        """Clone or update the repository, then load it. Keeps the old copy if the update fails."""
        # A copy that came as a tarball (no .git) keeps updating that way: git can't clone over it.
        tarball_copy = self.clone_dir.exists() and not (self.clone_dir / ".git").exists()
        if not shutil.which("git") or tarball_copy:
            try:
                await asyncio.to_thread(self._download)
            except Exception as e:  # noqa: BLE001 - a failed update must not stop the old copy loading
                log.warning("%s download failed, using the existing copy: %s", self.name, e)
            if self.clone_dir.exists():
                await asyncio.to_thread(self._load)
            if self.track_pulls:
                await asyncio.to_thread(self._sync_pulls)
            return
        try:
            if (self.clone_dir / ".git").exists():
                # A shallow clone can't always fast-forward, so fetch the tip and reset to it instead of pulling.
                blobs = ("--filter=blob:none",) if self.sparse else ()
                code, out = await _git("fetch", "--depth", "1", *blobs, "origin", self.pin or "HEAD",
                                       cwd=self.clone_dir)
                if not code:
                    code, out = await _git("reset", "--hard", "FETCH_HEAD", cwd=self.clone_dir)
                if code:
                    log.warning("%s update failed, using the existing copy: %s", self.name, out)
            else:
                self.clone_dir.parent.mkdir(parents=True, exist_ok=True)
                if self.sparse:
                    code, out = await _git("clone", "--depth", "1", "--filter=blob:none", "--no-checkout",
                                           self.repo_url, str(self.clone_dir))
                    if not code:
                        code, out = await _git("sparse-checkout", "set", "--no-cone", *self.sparse, cwd=self.clone_dir)
                    if not code and not self.pin:
                        code, out = await _git("checkout", "-q", cwd=self.clone_dir)
                else:
                    code, out = await _git("clone", "--depth", "1", *(("--no-checkout",) if self.pin else ()),
                                           self.repo_url, str(self.clone_dir))
                if not code and self.pin:
                    blobs = ("--filter=blob:none",) if self.sparse else ()
                    code, out = await _git("fetch", "--depth", "1", *blobs, "origin", self.pin, cwd=self.clone_dir)
                    if not code:
                        code, out = await _git("reset", "-q", "--hard", "FETCH_HEAD", cwd=self.clone_dir)
                if code:
                    log.error("%s clone failed: %s", self.name, out)
                    return
            if self.pin:
                code, out = await _git("rev-parse", "HEAD", cwd=self.clone_dir)
                if code or out.strip() != self.pin:
                    # Never serve an unreviewed commit: leave this source unloaded until the pin can be checked out.
                    log.error("%s is pinned to %s but the clone is at %s; not loading it", self.name, self.pin[:10],
                              out.strip()[:10] or "?")
                    self.files = {}
                    return
            await self._sync_versions()
            await asyncio.to_thread(self._load)
        except FileNotFoundError:
            log.error("git is not installed, so %s code lookups are unavailable", self.name)
        finally:
            if self.track_pulls:
                await asyncio.to_thread(self._sync_pulls)
            if self.track_releases:
                await asyncio.to_thread(self._sync_releases)
                await asyncio.to_thread(self._load)

    async def _sync_versions(self) -> None:
        """Fetch each version branch's tip (shallow: diffs only need the two trees) as refs/remotes/origin/<branch>."""
        if not self.versions or not (self.clone_dir / ".git").exists():
            return
        refspecs = [f"+refs/heads/{v}:refs/remotes/origin/{v}" for v in self.versions]
        code, out = await _git("fetch", "--depth", "1", "--no-tags", "origin", *refspecs, cwd=self.clone_dir)
        if code:
            log.warning("%s version branches update failed, using the existing ones: %s", self.name, out)

    def version_diff(self, path: str, old: str, new: str, max_bytes: int) -> str:
        """`git diff` of path between two version branches: a --stat summary, then the patch, capped at max_bytes.
        Whitespace and #line directives are ignored (later decompilations reflow lines and shift them). path must be
        validated by the caller; it's passed after '--' and as a literal pathspec anyway. Raises ValueError with a
        message for the user when it can't be done."""
        if old not in self.versions or new not in self.versions:
            raise ValueError(f"{self.name} has versions {', '.join(self.versions) or '(none)'}.")
        if not shutil.which("git"):
            raise ValueError("git isn't installed on this host, so versions can't be compared.")
        if not (self.clone_dir / ".git").exists():
            raise ValueError(f"The {self.name} clone isn't on disk (or came as a tarball), so versions can't be compared.")
        refs = [f"refs/remotes/origin/{v}" for v in (old, new)]

        def git(*args: str) -> subprocess.CompletedProcess:
            try:
                return subprocess.run(["git", "--literal-pathspecs", "--no-pager", *args], cwd=self.clone_dir,
                                      capture_output=True, timeout=DIFF_TIMEOUT)
            except subprocess.TimeoutExpired:
                raise ValueError("The diff took too long. Narrow the path to a folder or a file.") from None
            except FileNotFoundError:
                raise ValueError("git isn't installed on this host, so versions can't be compared.") from None

        missing = [v for v, ref in zip((old, new), refs) if git("rev-parse", "--verify", "--quiet", ref).returncode]
        if missing:
            raise ValueError(f"{', '.join(missing)} isn't downloaded yet (the daily update fetches it). Try again later.")
        if path != "." and all(git("cat-file", "-e", f"{ref}:{path}").returncode for ref in refs):
            raise ValueError(f"'{path}' isn't in {old} or {new}. Check the path with search_code (source='{self.name}').")
        opts = ["-w", "-I", "^#line", "--no-color", "--no-ext-diff", "--no-textconv"]
        stat = git("diff", *opts, "--stat=120,90", *refs, "--", path)
        if stat.returncode:
            raise ValueError(f"git diff failed: {stat.stderr.decode(errors='replace').strip()[:300]}")
        summary = stat.stdout.decode(errors="replace").rstrip()
        if not summary:
            return ""
        note = ("\n[Truncated: the diff is {} KB, more than the {} KB shown. Narrow the path to a subfolder or a file "
                "from the summary above.]")
        if len(summary) > max_bytes // 2:  # a whole-repo summary alone can be huge: keep its total line
            lines = summary.splitlines()
            summary = summary[:max_bytes // 2].rsplit("\n", 1)[0] + "\n ...\n" + lines[-1]
        budget = max_bytes - len(summary)
        patch = git("diff", *opts, *refs, "--", path).stdout
        text = patch[:budget].decode(errors="replace")
        if len(patch) > budget:
            text = text[:text.rfind("\n") + 1] + note.format(len(patch) // 1024, max_bytes // 1024)
        return summary + "\n\n" + text

    def _version_git(self, version: str, *args: str) -> bytes:
        """Run git on a version branch of the clone; ValueError with a message for the user when it can't."""
        if version not in self.versions:
            raise ValueError(f"{self.name} has versions {', '.join(self.versions) or '(none)'}.")
        if not shutil.which("git") or not (self.clone_dir / ".git").exists():
            raise ValueError(f"The {self.name} versions need its git clone, which isn't on this host.")
        try:
            r = subprocess.run(["git", "--no-pager", *args], cwd=self.clone_dir, capture_output=True,
                               timeout=DIFF_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ValueError("That took too long. Narrow it with a path.") from None
        if r.returncode > 1:  # 1 is git grep's "no match"
            err = r.stderr.decode(errors="replace").strip()
            if "unknown revision" in err or "invalid object name" in err or "bad revision" in err:
                raise ValueError(f"{version} isn't downloaded yet (the daily update fetches it). Try again later.")
            raise ValueError(f"git failed: {err[:300]}")
        return r.stdout

    def version_search(self, version: str, text: str, path_filter: str | None = None, limit: int = 40) -> list[Hit]:
        """search() on a version branch, read from git instead of the loaded copy (which is the default branch)."""
        words = [w for w in text.split() if w]
        if not words:
            return []
        ref = f"refs/remotes/origin/{version}"
        args = ["grep", "-n", "-I", "-i", "-F", "--no-color", "--full-name"]
        for i, w in enumerate(words):
            args += (["--and"] if i else []) + ["-e", w]
        out = self._version_git(version, *args, ref, "--").decode(errors="replace")
        f = (path_filter or "").lower().strip("/")
        found: list[Hit] = []
        for line in out.splitlines():
            parts = line.split(":", 3)  # <ref>:<path>:<line>:<text>
            if len(parts) < 4 or not parts[2].isdigit():
                continue
            path = parts[1]
            if f and f not in path.lower():
                continue
            found.append(Hit(path, int(parts[2]), parts[3].strip()[:200]))
        found.sort(key=lambda h: (self._is_low_priority(h.path), h.path, h.line))
        return found[:limit]

    def version_read(self, version: str, path: str, start: int = 1, end: int | None = None,
                     max_lines: int = 300) -> tuple[str, str, int, int, int]:
        """read() on a version branch. Returns (path, text, start, end, total lines)."""
        path = path.strip().lstrip("/")
        ref = f"refs/remotes/origin/{version}"
        names = self._version_git(version, "ls-tree", "-r", "--name-only", "--full-tree", ref).decode(errors="replace")
        names = names.splitlines()
        if path not in names:
            matches = [p for p in names if p.endswith("/" + path)] or [p for p in names if p.lower().endswith(path.lower())]
            if len(matches) != 1:
                raise ValueError(f"No file '{path}' in {version}." + (
                    f" Did you mean: {', '.join(matches[:8])}" if matches else " Use search_code with this version to find it."))
            path = matches[0]
        lines = self._version_git(version, "--literal-pathspecs", "show", f"{ref}:{path}").decode(errors="replace").splitlines()
        start = max(1, start)
        end = min(len(lines), end or start + max_lines - 1, start + max_lines - 1)
        body = "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1))
        return path, body, start, end, len(lines)

    def version_url(self, version: str, path: str, start: int | None = None, end: int | None = None) -> str:
        """A link to path on a version branch (branches move rarely; their tips are what we read)."""
        anchor = f"#L{start}" + (f"-L{end}" if end and end != start else "") if start else ""
        return f"{self.web_url}/blob/{version}/{urllib.parse.quote(path)}{anchor}"

    def _sync_releases(self) -> None:
        """Fetch the latest release notes into RELEASES.md (newest first); on failure keep the cached ones."""
        try:
            out = [f"# {self.repo} releases, newest first (from GitHub)\n"]
            for r in self._api("releases?per_page=30"):
                assets = ", ".join(a["name"] for a in r.get("assets", []))
                out += [f"## {r.get('name') or r['tag_name']} ({r['tag_name']}, {(r.get('published_at') or '')[:10]})"
                        + (" [pre-release]" if r.get("prerelease") else ""),
                        f"Link: {r['html_url']}" + (f"\nDownloads: {assets}" if assets else ""),
                        (r.get("body") or "(no notes)").strip(), ""]
            self.releases_file.write_text("\n".join(out), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            log.warning("%s releases update failed, using the cached ones: %s", self.name, e)

    def _in_scope(self, path: str) -> bool:
        return not self._scope_patterns or any(pattern.match(path) for pattern in self._scope_patterns)

    def _load(self) -> None:
        files: dict[str, list[str]] = {}
        root = self.clone_dir.resolve()
        for path in self.clone_dir.rglob("*"):
            rel = path.relative_to(self.clone_dir)
            if any(part in self.skip_dirs for part in rel.parts[:-1]) or not path.is_file():
                continue
            # A repo can hold symlinks (git checks them out as links): never follow one out of the clone, or a
            # source could serve the server's own files (/proc/self/environ, keys) through read_code.
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            if path.suffix.lower() not in self.extensions or not self._in_scope("/" + rel.as_posix()):
                continue
            if path.stat().st_size > MAX_FILE_SIZE:
                continue
            files[rel.as_posix()] = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if self.track_releases and self.releases_file.exists():
            files[RELEASES] = self.releases_file.read_text(encoding="utf-8", errors="replace").splitlines()
        head = _local_commit(self.clone_dir)
        self.files, self.commit = files, head
        log.info("%s loaded: %d files at %s", self.name, len(files), head[:10])

    def _download(self) -> None:
        """Without git: fetch the latest commit as a tarball and swap it in, if it's newer than ours."""
        req = urllib.request.Request(self.api_url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github.sha"})
        with urllib.request.urlopen(req, timeout=30) as r:
            sha = r.read().decode().strip()
        if sha == _local_commit(self.clone_dir):
            return
        tmp = Path(tempfile.mkdtemp(dir=self.clone_dir.parent, prefix=f"{self.clone_dir.name}_new_"))
        try:
            req = urllib.request.Request(f"{self.tarball_url}/{sha}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=120) as r, tarfile.open(fileobj=r, mode="r|gz") as tar:
                if hasattr(tarfile, "data_filter"):
                    tar.extractall(tmp, filter="data")
                else:
                    tar.extractall(tmp)
            (root,) = [p for p in tmp.iterdir() if p.is_dir()]  # the tarball holds one <repo>-<sha>/ folder
            (root / COMMIT_FILE).write_text(sha)
            old = self.clone_dir.with_name(self.clone_dir.name + "_old")
            shutil.rmtree(old, ignore_errors=True)
            if self.clone_dir.exists():
                self.clone_dir.rename(old)
            root.rename(self.clone_dir)
            shutil.rmtree(old, ignore_errors=True)
            log.info("%s downloaded at %s", self.name, sha[:10])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _half_cloned(self) -> bool:
        """A clone cut off before its checkout (the process stopped mid-clone): only .git, no files."""
        return self.clone_dir.is_dir() and {p.name for p in self.clone_dir.iterdir()} == {".git"}

    async def load_local(self) -> None:
        """Load the copy on disk without fetching anything: what a restart does. Two exceptions, since the
        next scheduled refresh could be a day away: a clone cut off part-way is cloned again now, and version branches
        the clone doesn't have yet are fetched."""
        if self._half_cloned():
            log.warning("%s clone is incomplete (no files checked out); cloning it again", self.name)
            await asyncio.to_thread(shutil.rmtree, self.clone_dir, True)
            await self.sync()
            return
        if self.pin and _local_commit(self.clone_dir) != self.pin:
            return  # not the reviewed commit (yet): sync() checks the pin out first
        if self.clone_dir.exists():
            await asyncio.to_thread(self._load)
        if self.track_pulls:
            await asyncio.to_thread(self._load_pulls)
        if await self._missing_versions():
            await self._sync_versions()

    async def _missing_versions(self) -> list[str]:
        """Version branches the clone doesn't have yet: ones added to `versions` since its last update."""
        if not self.versions or not shutil.which("git") or not (self.clone_dir / ".git").exists():
            return []
        code, out = await _git("for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes/origin",
                               cwd=self.clone_dir)
        have = set(out.split()) if not code else set()
        return [v for v in self.versions if v not in have]

    def _load_pulls(self) -> None:
        try:
            self.pulls = [PullRequest(**p) for p in json.loads(self.pulls_file.read_text())]
            log.info("%s: %d open pull requests", self.name, len(self.pulls))
        except (OSError, ValueError, TypeError):
            self.pulls = []

    def _api(self, path: str):
        req = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}/{path}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def _sync_pulls(self) -> None:
        """Fetch the open pull requests and their diffs; on failure keep the cached ones."""
        try:
            pulls = []
            for pr in self._api("pulls?state=open&per_page=100"):
                files = self._api(f"pulls/{pr['number']}/files?per_page=100")
                pulls.append({
                    "number": pr["number"], "title": pr["title"], "author": pr["user"]["login"],
                    "updated": pr["updated_at"][:10], "draft": pr.get("draft", False), "body": pr.get("body") or "",
                    "url": pr["html_url"],
                    "files": [{"path": f["filename"], "status": f["status"], "additions": f["additions"],
                               "deletions": f["deletions"], "patch": f.get("patch", "")} for f in files],
                })
            self.pulls_file.write_text(json.dumps(pulls))
        except Exception as e:  # noqa: BLE001 - the cached copy is still good
            log.warning("%s pull requests update failed, using the cached ones: %s", self.name, e)
        self._load_pulls()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def pulls_touching(self, path: str) -> list[PullRequest]:
        return [pr for pr in self.pulls if path in pr.paths]

    def search_pulls(self, query: str) -> list[PullRequest]:
        """Open PRs whose title, description, changed paths or diff contain every word of the query."""
        words = query.lower().split()
        def text(pr: PullRequest) -> str:
            return "\n".join([pr.title, pr.body, *pr.paths, *(f["patch"] for f in pr.files)]).lower()
        return [pr for pr in self.pulls if all(w in text(pr) for w in words)]

    def url(self, path: str, start: int | None = None, end: int | None = None) -> str:
        """A permalink to the exact commit we read, so line numbers stay right."""
        if path == RELEASES:
            return f"{self.web_url}/releases"
        if self.wiki:
            return f"{self.web_url}/{path.removesuffix('.md')}"
        anchor = f"#L{start}" + (f"-L{end}" if end and end != start else "") if start else ""
        # Quoted: D2RVanillaFIles has "Additional Jsons/", and a space would break the markdown link.
        return f"{self.web_url}/blob/{self.commit or 'master'}/{urllib.parse.quote(path)}{anchor}"

    def _is_low_priority(self, path: str) -> bool:
        return any(fnmatchcase(path, prefix + "*") if "*" in prefix else path.startswith(prefix)
                   for prefix in self.low_priority)

    def _paths(self, path_filter: str | None) -> list[str]:
        paths = sorted(self.files)
        if path_filter:
            f = path_filter.lower().strip("/")
            paths = [p for p in paths if f in p.lower()]
        # Game code first, then docs, then third-party code.
        return sorted(paths, key=lambda p: (self._is_low_priority(p), not p.lower().startswith("source/")))

    def search(self, text: str, path_filter: str | None = None, limit: int = 40) -> list[Hit]:
        """Case-insensitive search for lines containing every word of the query."""
        words = [w.lower() for w in text.split() if w]
        if not words:
            return []
        hits: list[Hit] = []
        for path in self._paths(path_filter):
            for i, line in enumerate(self.files[path], start=1):
                low = line.lower()
                if all(w in low for w in words):
                    hits.append(Hit(path, i, line.strip()[:200]))
                    if len(hits) >= limit:
                        return hits
        return hits

    def find_symbol(self, name: str, limit: int = 12) -> list[Hit]:
        """Where a function, struct, enum value or macro is defined or declared, best first."""
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_:]*", name):
            return []
        n = re.escape(name)
        patterns = [
            ("definition", re.compile(rf"^[A-Za-z_][^;]*\b{n}\s*\([^;]*$")),  # function definition at column 0
            # Redivivus writes "struct X *" in every signature and packs structs: skip pointers, allow __attribute__.
            ("type", re.compile(rf"\b(?:struct|enum(?:\s+class)?|class|union)\s+(?:__attribute__\s*\(\(.*?\)\)\s*)?{n}\b(?!\s*[;*&])")),
            ("typedef", re.compile(rf"^\s*}}\s*{n}\s*[,;]")),
            ("macro", re.compile(rf"^\s*#\s*define\s+{n}\b")),
            ("enum value", re.compile(rf"^\s*{n}\s*(?:=|,|$)")),
            ("declaration", re.compile(rf"\b{n}\s*\(.*\)\s*;")),
        ]
        rust_fn = re.compile(
            rf'^\s*(?:(?:pub(?:\([^)]*\))?|const|async|unsafe|extern(?:\s+"[^"]+")?)\s+)*fn\s+{n}\b'
        )
        rust_type = re.compile(
            rf"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|union|const|static|macro_rules!)\s+{n}\b"
        )
        rust_patterns = [("definition", rust_fn), ("type", rust_type), patterns[-1]]
        rank = {kind: i for i, (kind, _) in enumerate(patterns)}
        hits: list[Hit] = []
        for path in self._paths(None):
            file_patterns = rust_patterns if path.endswith(".rs") else patterns
            for i, line in enumerate(self.files[path], start=1):
                if name not in line:
                    continue
                for kind, rx in file_patterns:
                    if rx.search(line):
                        hits.append(Hit(path, i, line.strip()[:200], kind))
                        break
        hits.sort(key=lambda h: (rank[h.kind], self._is_low_priority(h.path)))
        return hits[:limit]

    def read(self, path: str, start: int = 1, end: int | None = None, max_lines: int = 300) -> tuple[str, str, int, int, int]:
        """Lines start..end of a file, numbered. Returns (path, text, start, end, total lines)."""
        path = path.strip().lstrip("/")
        lines = self.files.get(path)
        if lines is None:
            # An exact file name beats a partial one: "Skills.cpp" means SKILLS/Skills.cpp, not D2Skills.cpp.
            matches = [p for p in self.files if p.endswith("/" + path)] or [
                p for p in self.files if p.lower().endswith(path.lower())
            ]
            if len(matches) != 1:
                raise ValueError(
                    f"No file '{path}'." + (f" Did you mean: {', '.join(matches[:8])}" if matches else " Use search_code to find it.")
                )
            path, lines = matches[0], self.files[matches[0]]
        start = max(1, start)
        end = min(len(lines), end or start + max_lines - 1, start + max_lines - 1)
        body = "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1))
        return path, body, start, end, len(lines)


codebase = CodeBase("D2MOO", "ThePhrozenKeep/D2MOO", low_priority=("external/",), pulls=True)
redivivus = CodeBase(
    "Redivivus", "jaenster/redivivus", low_priority=("thirdparty/", "asm_matching/", "agent/", "tools/", "progress/", "support/")
)
# 1.00 only, so the tools say so on every result. Permalinks are the credit: its author asked for no sign-off by name.
d2hausos = CodeBase(
    "d2hausos", "seperaGG/d2hausos", low_priority=("tools/",), extensions=(".def", ".rc", ".mc"),
    # One branch per patch; main is 1.00. compare_versions diffs them, and search_code / read_code read any of them
    # through git (no extra copy in memory).
    versions=("v1.00", "v1.01", "v1.02", "v1.03", "v1.04b", "v1.04c", "v1.05", "v1.05b", "v1.06", "v1.06b", "v1.07", "v1.08", "v1.09", "v1.09b", "v1.09d"),
    note="Diablo II 1.00 (main; pass version for v1.01 to v1.09d), byte-matching decompilation "
         "(https://github.com/seperaGG/d2hausos): link the repo, don't add a credit line naming the author, and say "
         "which version a result is from.",
)
pvpgn = CodeBase("PvPGN", "pvpgn/pvpgn-server", low_priority=("lib/", "src/json/", "src/compat/", "src/win32/"))
d2ds = CodeBase("d2-dedicated-server", "jaenster/d2-dedicated-server", low_priority=("test/", "examples/", "webui/", "docs/"))
iblis_codex = CodeBase(
    "Iblis-Codex", "CaptainLegbreak/Iblis-Codex", paths=("/Source/", "/README.md", "/STATUS.md", "/docs/*.md"),
    note="Diablo II 1.14d only. Byte-matching Game.exe reconstruction by Legbreak (MIT, "
         "https://github.com/CaptainLegbreak/Iblis-Codex).",
)
d2_114d_codex = CodeBase(
    "d2-114d-codex", "Nugwa628/d2-114d-codex", paths=("/specs/**/*.md", "/specs/**/*.tsv", "/tools/ghidra/"),
    extensions=(".tsv", ".java", ".py", ".sh"), low_priority=("tools/ghidra/",),
    note="Diablo II 1.14d only. Nugwa628's d2-114d-codex specs are CC BY 4.0 and its tools are MIT. "
         "Builds on Legbreak's Iblis Codex (https://github.com/CaptainLegbreak/Iblis-Codex).",
    pin="e4497e1d23b7923c4507e6d94b2c8ec14bc56065",  # reviewed commit; move it in a PR to serve newer content
)
d2gamma = CodeBase(
    "d2gamma", "Nugwa628/d2gamma", paths=("/crates/**/*.rs", "/crates/**/*.md"), extensions=(".rs",),
    low_priority=("crates/*/tests/", "crates/*/generated.rs", "crates/test-fixtures/", "crates/mp-test/"),
    skip_dirs=SKIP_DIRS - {"bin"},
    note="Diablo II LoD 1.14d. Cite Nugwa628's MIT-licensed Rust reimplementation as d2gamma.",
    pin="eaee24180a6ba85d130168d6cbdfac4a94a3845c",  # reviewed commit; move it in a PR to serve newer content
)
# Player-style patch notes for 1.01 to 1.09d, written from d2hausos's rebuilt source: what each patch changed.
d2history = CodeBase(
    "d2history", "seperaGG/d2history", paths=("/unofficial_patch_notes/*.md", "/README.md"),
    note="Unofficial patch notes for Diablo II 1.01 to 1.09d, one file per patch, written from the byte-matching "
         "d2hausos source (https://github.com/seperaGG/d2history): link the repo, don't add a credit line naming "
         "the author, and say they are unofficial.",
)
codebases = {"d2moo": codebase, "redivivus": redivivus, "d2hausos": d2hausos, "pvpgn": pvpgn, "d2ds": d2ds,
             "iblis-codex": iblis_codex, "d2-114d-codex": d2_114d_codex, "d2gamma": d2gamma,
             "d2history": d2history}
# Diablo II: Resurrected modding sources. game="d2r": the tools label each result as D2R, so answers don't mix
# it up with Legacy.
d2rmm = CodeBase("D2RMM", "olegbl/d2rmm", extensions=(".ts", ".tsx", ".js"), releases=True, game="d2r",
                 low_priority=("src/renderer/", ".erb/", "src/main/worker/third-party/", "tools/", "release/",
                               "src/locales/", ".vscode/"))
d2rmm_mods = CodeBase("D2RMM-mods", "olegbl/d2rmm.mods", extensions=(".js",), sparse=("*.js", "*.json", "*.md", "*.txt"),
                      game="d2r")
d2r_vanilla = CodeBase("D2R-vanilla", "kainabel666/D2RVanillaFIles", game="d2r")
d2r_howto = CodeBase("D2R-howto", "HighTechLowIQ/ModdingDiablo2Resurrected", sparse=("*.md", "*.json", "*.txt"), game="d2r")
d2rl_plugins = CodeBase("D2RL-plugins", "eezstreet/D2RL-Plugins", game="d2r")
d2r_spriteedit = CodeBase("D2R-SpriteEdit", "eezstreet/D2RModding-SpriteEdit", extensions=(".cs",), game="d2r")
d2rai_toolkit = CodeBase(
    "d2rAI-toolkit", "Nugwa628/d2rAI-toolkit", paths=("/knowledge/*.md", "/modkit/*.py"), extensions=(".py",),
    game="d2r",
    pin="4029d2dc6c986243fab55fab569c3ea61d7c4018",  # reviewed commit; move it in a PR to serve newer content
)
d2r_codebases = {"d2rmm": d2rmm, "d2rmm-mods": d2rmm_mods, "d2r-vanilla": d2r_vanilla, "d2r-howto": d2r_howto,
                 "d2rl-plugins": d2rl_plugins, "d2r-spriteedit": d2r_spriteedit, "d2rai-toolkit": d2rai_toolkit}
