"""
The diablo2.org knowledge base and Phrozen Keep download catalogue, kept in memory for the assistant.

Data comes from diablo2.org's public endpoints, never from d2mods.info:
- /llms-kb.txt       every knowledge base article as markdown, in one file
- /llms-full.txt     the site's own pages: guides (incl. modding with AI), patch notes, and its mod, server,
                     tool and community directory
- /api/kb            article and category metadata
- /api/downloads     the download catalogue

A copy is cached in <data dir>/library/ so a restart loads the last good data if the site is unreachable.
Search is BM25 over titles, categories, authors and text; ~500 articles and ~1,200 downloads need no
vector store.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field

import aiohttp

from .config import DATA_DIR, USER_AGENT

log = logging.getLogger(__name__)

FILES = (("kb.json", "/api/kb"), ("downloads.json", "/api/downloads"), ("llms-kb.txt", "/llms-kb.txt"), ("llms-full.txt", "/llms-full.txt"))
CACHE_DIR = DATA_DIR / "library"
BASE_URL = os.environ.get("DIABLO2_ORG_URL", "https://diablo2.org").strip().rstrip("/")

_WORD = re.compile(r"[a-z0-9][a-z0-9._]*[a-z0-9]|[a-z0-9]")
# Common words that carry no meaning for search.
_STOP = set(
    "a an and are as at be but by can do does for from has have how i if in into is it its my of on or so "
    "that the their them then there these this to was what when where which who why will with you your".split()
)

# Words people use for the same thing, so "LLMs to mod D2" finds "Modding with an AI assistant".
_ALIASES = {
    "llm": "ai", "llms": "ai", "chatgpt": "ai", "gpt": "ai", "claude": "ai", "copilot": "ai",
    "d2": "diablo", "d2r": "resurrected", "lod": "destruction",
    "max": "maximum", "raise": "increase", "bigger": "increase", "larger": "increase",
    "beginner": "start", "newbie": "start", "scratch": "start", "noob": "start",
    "merc": "hireling", "mercs": "hireling", "mercenary": "hireling", "mercenaries": "hireling",
    "rw": "runeword", "rws": "runeword", "tc": "treasureclass", "tcs": "treasureclass",
    "loot": "drop treasureclass", "drop": "treasureclass", "drops": "treasureclass", "dmg": "damage",
    "mf": "magic find", "ctc": "chance cast", "id": "number", "ids": "id number",
    "make": "create", "making": "creating", "create": "make", "creating": "making",
}


def _stem(word: str) -> str:
    """A light suffix stripper: "creating", "created" and "creates" all become "creat"; "modding" becomes "mod"."""
    if len(word) <= 3 or not word.isalpha():
        return word
    for suffix in ("ing", "ed", "es", "s", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            if suffix == "s" and word.endswith(("ss", "us", "is")):
                return word
            word = word[: -len(suffix)]
            if suffix in ("ing", "ed") and len(word) > 3 and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            return word
    return word


def tokenize(text: str, expand: bool = False) -> list[str]:
    """Lowercase stemmed words, keeping file names and versions like itemstatcost.txt and 1.13c whole.
    With expand (for queries), also adds the words in _ALIASES."""
    out: list[str] = []
    for tok in _WORD.findall(text.lower()):
        if tok in _STOP:
            continue
        stem = _stem(tok)
        out.append(stem)
        if expand and tok in _ALIASES:
            out.extend(_stem(w) for w in _ALIASES[tok].split())
        # "skills.txt" should also match "skills"; "1.10f" and "v1.10x" should also match "1.10".
        if "." in tok:
            base = tok.split(".")[0]
            if base and base not in _STOP and not base.isdigit():
                out.append(_stem(base))
            m = re.match(r"^v?(\d+\.\d+)[a-z]?$", tok)
            if m and m.group(1) != tok:
                out.append(m.group(1))
    return out


class BM25:
    """Okapi BM25 over weighted fields. Each document is a list of (text, weight) pairs."""

    def __init__(self, docs: list[list[tuple[str, float]]], k1: float = 1.4, b: float = 0.7) -> None:
        self.k1, self.b = k1, b
        self.tf: list[Counter[str]] = []
        self.lengths: list[float] = []
        df: Counter[str] = Counter()
        for fields in docs:
            tf: Counter[str] = Counter()
            for text, weight in fields:
                for tok in tokenize(text):
                    tf[tok] += weight
            self.tf.append(tf)
            self.lengths.append(sum(tf.values()))
            df.update(tf.keys())
        n = max(len(docs), 1)
        self.avg = (sum(self.lengths) / n) or 1.0
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, limit: int = 10, allow: set[int] | None = None) -> list[tuple[int, float]]:
        terms = [t for t in dict.fromkeys(tokenize(query, expand=True)) if t in self.idf]
        # Column names are often typed as two words: "hit class" for hitclass, "save bits" for savebits.
        words = [w for w in _WORD.findall(query.lower()) if w not in _STOP]
        terms += [c for c in dict.fromkeys(_stem(a + b) for a, b in zip(words, words[1:])) if c in self.idf and c not in terms]
        if not terms:
            return []
        scores: list[tuple[int, float]] = []
        for i, tf in enumerate(self.tf):
            if allow is not None and i not in allow:
                continue
            s = 0.0
            norm = self.k1 * (1 - self.b + self.b * self.lengths[i] / self.avg)
            for t in terms:
                f = tf.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + norm)
            if s > 0:
                scores.append((i, s))
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:limit]


@dataclass
class Article:
    id: str  # "<category>/<slug>"
    title: str
    category: str
    category_title: str
    version_label: str  # The Keep's version label for the category, e.g. "1.10 to 1.14". Not verified.
    url: str
    author: str
    credit: str
    posted: str
    views: int
    summary: str
    body: str
    headings: list[str] = field(default_factory=list)
    site: bool = False  # One of diablo2.org's own pages, not a knowledge base article archived from the Keep.


@dataclass
class Download:
    id: int
    title: str
    version: str
    section: str
    category: str
    category_path: str
    filename: str
    description: str
    uploaded: str
    keep_downloads: int
    status: str  # available (downloadable now) | pending (saved, not hosted yet) | lost
    bytes: int | None
    sha256: str
    file_url: str  # A working download link, when there is one.
    url: str
    original_url: str


def format_bytes(n: int | None) -> str:
    if n is None:
        return ""
    if n < 1024:
        return f"{n} B"
    v = n / 1024
    for unit in ("KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}" if v < 10 else f"{v:.0f} {unit}"
        v /= 1024
    return ""


def _parse_llms_kb(text: str) -> dict[str, tuple[str, str]]:
    """Split llms-kb.txt into {page url: (title, markdown body)}."""
    out: dict[str, tuple[str, str]] = {}
    for section in re.split(r"\n---\n\n(?=# )", text):
        m = re.match(r"# (.+)\n\n((?:- .*\n)+)\n?", section)
        if not m:
            continue
        src = re.search(r"^- Source: (\S+)", m.group(2), re.M)
        if src:
            out[src.group(1)] = (m.group(1).strip(), section[m.end():].strip())
    return out


# Keep news, interviews and jokes mention every topic in passing; they should rank below the guides.
_ARCHIVE_PENALTY = {
    "keep-updates": 0.4, "interviews": 0.3, "humor": 0.4, "naming-resources": 0.3,
    "mod-concepts": 0.3, "historical-references": 0.3, "mod-reviews": 0.15, "faq": 0.2,
}

# diablo2.org's own pages, by the first segment of their path.
SITE_SECTIONS = {
    "play": "diablo2.org: Playing and patches",
    "guides": "diablo2.org: Guides",
    "modding": "diablo2.org: Modding guides",
    "history": "diablo2.org: History",
    "mods": "diablo2.org: Mod directory",
    "servers": "diablo2.org: Private server directory",
    "tools": "diablo2.org: Tool directory",
    "community": "diablo2.org: Communities",
}


def _parse_llms_full(text: str) -> list[Article]:
    """Split llms-full.txt into an Article per page. The first section is the site header, with no URL."""
    out: list[Article] = []
    for section in re.split(r"\n---\n\n(?=# )", text):
        m = re.match(r"# (.+)\n\nURL: (\S+)\n((?:[A-Z][\w ]*: .*\n)*)", section)
        if not m:
            continue
        title, url, meta = m.group(1).strip(), m.group(2), m.group(3)
        path = url.split("://", 1)[-1].split("/", 1)[-1].strip("/")
        sec = path.split("/", 1)[0]
        body = section[m.end():].strip()
        summary = re.match(r"(?:> )?(.+)", body)
        versions = re.search(r"^- Game versions: (.+)$", body, re.M)
        updated = re.search(r"^(?:Updated|Released): (.+)$", meta, re.M)
        out.append(
            Article(
                id=path,
                title=title,
                category=f"site-{sec}",
                category_title=SITE_SECTIONS.get(sec, "diablo2.org"),
                version_label=versions.group(1) if versions else "",
                url=url,
                author="",
                credit="",
                posted=updated.group(1) if updated else "",
                views=0,
                summary=summary.group(1).strip() if summary else "",
                body=body,
                headings=re.findall(r"^#{2,3} (.+)$", body, re.M),
                site=True,
            )
        )
    return out


class Library:
    def __init__(self) -> None:
        self.articles: list[Article] = []
        self.downloads: list[Download] = []
        self.categories: dict[str, dict] = {}
        self.download_categories: dict[str, dict] = {}
        self._article_index: BM25 | None = None
        self._download_index: BM25 | None = None
        self._title_tokens: list[set[str]] = []
        self._by_article_id: dict[str, Article] = {}
        self._by_url: dict[str, Article] = {}
        self._by_download_id: dict[int, Download] = {}

    @property
    def ready(self) -> bool:
        return bool(self.articles)

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    async def refresh(self) -> bool:
        """Fetch the latest data from diablo2.org. Falls back to the disk cache if that fails."""
        base = BASE_URL
        try:
            timeout = aiohttp.ClientTimeout(total=120)
            async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT}) as session:
                raw = {}
                for name, path in FILES:
                    async with session.get(base + path) as resp:
                        resp.raise_for_status()
                        raw[name] = await resp.text()
            self._load(raw)
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            for name, text in raw.items():
                (CACHE_DIR / name).write_text(text, encoding="utf-8")
            log.info("Library refreshed from %s: %d articles, %d downloads", base, len(self.articles), len(self.downloads))
            return True
        except Exception:
            log.exception("Library refresh from %s failed", base)
            if not self.ready:
                self.load_cache()
            return False

    def load_cache(self) -> bool:
        try:
            raw = {name: (CACHE_DIR / name).read_text(encoding="utf-8") for name, _ in FILES[:3]}
        except FileNotFoundError:
            log.warning("No library cache in %s yet", CACHE_DIR)
            return False
        full = CACHE_DIR / "llms-full.txt"  # Caches from before the site's pages were indexed don't have it.
        raw["llms-full.txt"] = full.read_text(encoding="utf-8") if full.exists() else ""
        self._load(raw)
        log.info("Library loaded from cache: %d articles, %d downloads", len(self.articles), len(self.downloads))
        return True

    def _load(self, raw: dict[str, str]) -> None:
        kb = json.loads(raw["kb.json"])["data"]
        dl = json.loads(raw["downloads.json"])["data"]
        bodies = _parse_llms_kb(raw["llms-kb.txt"])

        categories = {c["slug"]: c for c in kb["categories"]}
        articles: list[Article] = []
        for a in kb["articles"]:
            cat = categories.get(a["category"], {})
            slug = a["url"].rstrip("/").rsplit("/", 1)[-1]
            body = bodies.get(a["url"], ("", ""))[1]
            articles.append(
                Article(
                    id=f"{a['category']}/{slug}",
                    title=a["title"],
                    category=a["category"],
                    category_title=cat.get("title", a["category"]),
                    version_label="Diablo II: Resurrected" if cat.get("game") == "d2r" else cat.get("appliesTo", ""),
                    url=a["url"],
                    author=a.get("author") or "",
                    credit=a.get("credit") or "",
                    posted=a.get("posted") or "",
                    views=a.get("views") or 0,
                    summary=a.get("summary") or "",
                    body=body,
                    headings=re.findall(r"^#{2,3} (.+)$", body, re.M),
                )
            )

        downloads = [
            Download(
                id=d["id"],
                title=d["title"],
                version=d.get("version") or "",
                section=d["section"],
                category=d["category"],
                category_path=d["categoryPath"],
                filename=d.get("filename") or "",
                description=d.get("description") or "",
                uploaded=d.get("uploaded") or "",
                keep_downloads=d.get("keepDownloads") or 0,
                status=d["status"],
                bytes=d.get("bytes"),
                sha256=d.get("sha256") or "",
                file_url=d.get("fileUrl") or "",
                url=d["url"],
                original_url=d["originalUrl"],
            )
            for d in dl["downloads"]
        ]

        # The site's own pages are searched alongside the knowledge base. Their categories go in the system prompt too.
        site_pages = _parse_llms_full(raw["llms-full.txt"])
        articles += site_pages
        for a in site_pages:
            categories.setdefault(a.category, {"slug": a.category, "title": a.category_title, "appliesTo": "diablo2.org's own pages"})

        # Popularity breaks ties, so the guide everyone reads ranks above a near-duplicate.
        self._article_index = BM25(
            [
                [(a.title, 6.0), (a.category_title, 2.0), (" ".join(a.headings), 2.0), (f"{a.author} {a.credit}", 1.0), (a.body, 1.0)]
                for a in articles
            ]
        )
        self._download_index = BM25(
            [[(d.title, 6.0), (d.category_path, 2.0), (d.filename, 2.0), (d.description, 1.0)] for d in downloads]
        )
        self.articles, self.downloads, self.categories = articles, downloads, categories
        self.download_categories = {c["slug"]: c for c in dl["categories"]}
        self._title_tokens = [set(tokenize(a.title)) for a in articles]
        self._by_article_id = {a.id: a for a in articles}
        self._by_url = {a.url.rstrip("/"): a for a in articles}
        self._by_download_id = {d.id: d for d in downloads}

    # ------------------------------------------------------------------
    # Lookup and search
    # ------------------------------------------------------------------

    def article(self, ref: str) -> Article | None:
        """Find an article by id ("file-guides/skills-txt"), page URL or path."""
        ref = ref.strip().rstrip("/")
        if ref in self._by_article_id:
            return self._by_article_id[ref]
        if ref in self._by_url:
            return self._by_url[ref]
        m = re.search(r"/kb/([^/?#]+/[^/?#]+)", ref) or re.search(r"/api/kb/([^/?#]+/[^/?#]+)", ref)
        if m:
            return self._by_article_id.get(m.group(1))
        return None

    def download(self, ref: int | str) -> Download | None:
        m = re.search(r"(\d+)\s*$", str(ref))
        return self._by_download_id.get(int(m.group(1))) if m else None

    def search_articles(self, query: str, limit: int = 8, category: str | None = None) -> list[Article]:
        if not self._article_index:
            return []
        allow = {i for i, a in enumerate(self.articles) if a.category == category} if category else None
        hits = self._article_index.search(query, len(self.articles), allow)
        top = max((s for _, s in hits), default=1.0)
        # Share of the query's weight that appears in the title: "add a new unique item" should find "Creating New
        # Uniques" over a long article that mentions every one of those words.
        idf = self._article_index.idf
        terms = {t for t in tokenize(query, expand=True) if t in idf}
        total = sum(idf[t] for t in terms) or 1.0

        def score(h: tuple[int, float]) -> float:
            in_title = sum(idf[t] for t in terms & self._title_tokens[h[0]]) / total
            return h[1] / top + 0.5 * in_title + self._prior(self.articles[h[0]])

        return [self.articles[i] for i, _ in sorted(hits, key=score, reverse=True)[:limit]]

    @staticmethod
    def _prior(a: Article) -> float:
        """Popularity breaks ties among Keep articles. The site's own pages are current and curated, so they
        rank like a well-read guide."""
        if a.site:
            return 0.4
        return 0.1 * math.log10(1 + a.views) - _ARCHIVE_PENALTY.get(a.category, 0.0)

    def search_downloads(
        self, query: str, limit: int = 8, section: str | None = None, available_only: bool = False
    ) -> list[Download]:
        if not self._download_index:
            return []
        allow = {
            i
            for i, d in enumerate(self.downloads)
            if (not section or d.section == section) and (not available_only or d.status == "available")
        }
        hits = self._download_index.search(query, limit * 3, allow)
        top = max((s for _, s in hits), default=1.0)
        ranked = sorted(hits, key=lambda h: h[1] / top + 0.05 * math.log10(1 + self.downloads[h[0]].keep_downloads), reverse=True)
        return [self.downloads[i] for i, _ in ranked[:limit]]

    def snippet(self, article: Article, query: str, length: int = 280) -> str:
        """The passage of an article that best matches the query."""
        return self.passage(article, query, length)[1]

    def passage(self, article: Article, query: str, length: int = 280) -> tuple[str, str]:
        """The section heading and passage of an article that best match the query."""
        terms = set(tokenize(query, expand=True))
        best, best_at, best_score = "", 0, -1
        for m in re.finditer(r"(?:[^\n]|\n(?!\n))+", article.body):
            para = m.group(0)
            score = len(terms & set(tokenize(para)))
            if score > best_score and len(para) > 40:
                best, best_at, best_score = para, m.start(), score
        text = re.sub(r"\s+", " ", best or article.summary).strip()
        text = text if len(text) <= length else text[: length - 1].rstrip() + "…"
        return (self.section_at(article, best_at) if best else ""), text

    # ------------------------------------------------------------------
    # Column lookup in the file guides
    # ------------------------------------------------------------------

    def file_guides(self, file: str) -> list[Article]:
        """Every guide to a data file, for all versions: "skills.txt" finds Skills.txt in each file guide category."""
        key = _norm(re.sub(r"\.(txt|json|tbl)$", "", file.strip().lower()))
        if not key:
            return []
        guides = [a for a in self.articles if "guide" in a.category or a.category == "charts-and-tables"]
        # Whole words first, so "monstats" doesn't also find MonStats2.txt; then any title containing it.
        word = re.compile(rf"(?<![a-z0-9]){re.escape(key)}s?(?![a-z0-9])")
        found = [a for a in guides if word.search(re.sub(r"[^a-z0-9]+", " ", a.title.lower()))]
        return found or [a for a in guides if key in _norm(a.title)]

    def column_entries(self, file: str, column: str) -> list[tuple[Article, str, str]]:
        """The entry for a column in each guide to a file, as (guide, section heading, entry text)."""
        col = _norm(column)
        out = []
        for a in self.file_guides(file):
            lines = a.body.split("\n")
            for i, line in enumerate(lines):
                if col not in _entry_names(line):
                    continue
                entry = [line]
                for nxt in lines[i + 1 :]:
                    if _entry_names(nxt) or nxt.startswith("#") or sum(map(len, entry)) > 1800:
                        break
                    entry.append(nxt)
                text = "\n".join(entry).strip()
                if len(text) > 2000:
                    text = text[:1999].rstrip() + "…"
                out.append((a, self.section_at(a, sum(len(x) + 1 for x in lines[:i])), text))
                break  # The first entry per guide; later matches are usually cross-references.
        return out

    def column_mentions(self, column: str, exclude: set[str], limit: int = 6) -> list[Article]:
        """Other guides and tutorials that mention a column, most mentions first."""
        word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(column.strip())}(?![A-Za-z0-9])", re.I)
        counted = [(len(word.findall(a.body)), a) for a in self.articles if a.id not in exclude and not a.site]
        return [a for n, a in sorted((c for c in counted if c[0]), key=lambda c: -c[0])[:limit]]

    @staticmethod
    def section_at(article: Article, pos: int) -> str:
        """The heading of the section containing a character offset."""
        heads = [m for m in re.finditer(r"^#{2,3} (.+)$", article.body, re.M) if m.start() <= pos]
        return heads[-1].group(1).strip() if heads else ""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


# The start of a column entry in a file guide, in the formats the Keep's guides use:
#   **HitClass:** ...   **mindam - maxdam**: ...   **Save Bits** and **Save Add:** ...   **Version** - ...
#   BQ. HitClass - ...  G. levelreq - ...   Column D: version   BaseId: ...   setid (column C) - ...
#   **MonDen (X)** ...  srvdofunc=...
_COLUMN_PREFIX = re.compile(r"^\s*column\s+[a-z0-9]{1,3}(?:\s*[:.]\s*|\s+)", re.I)
_LETTER_PREFIX = re.compile(r"^\s*(?:[-*]\s+)?(?:[A-Z]{1,2}(?:\s*[-,/]\s*[A-Z]{1,2})?\.\s+)?")
_NOT_COLUMNS = {"note", "notes", "warning", "example", "examples", "eg", "tip", "important", "values", "value", "usage", "default"}


def _entry_names(line: str) -> set[str]:
    """The column names a line starts an entry for, or an empty set if it isn't an entry."""
    if line.lstrip().startswith((">", "|", "#")):
        return set()
    m = _COLUMN_PREFIX.match(line)
    if m:  # "Column D: version", with the description on the next line, or "Column E UberCodeOddsGood: ..."
        head = re.split(r":|\s[-–]\s", line[m.end() :], maxsplit=1)[0]
    else:
        rest = line[_LETTER_PREFIX.match(line).end() :]
        # Prefer a colon as the separator, so "**mindam - maxdam**: ..." reads as two names, not "mindam".
        sep = (
            re.match(r"([^:=\n]{1,90}?)\s*:", rest)
            or re.match(r"([^:=\n]{1,40}?)(?:\s?=|\s[-–](?:\s|$))", rest)
            or re.match(r"\*\*([^*\n]{1,40})\*\*\s", rest)
        )
        if not sep:
            return set()
        head = sep.group(1)
    head = re.sub(r"\([^)]{0,12}\)|\*|\\", "", head).strip()
    names = [n for n in re.split(r"\s*(?:,|/|&|\band\b|\bto\b|\s[-–]\s)\s*", head) if n]
    if not names or any(len(n.split()) > 3 for n in names):
        return set()
    # Value lists ("0 = No", "1 - Kick") aren't columns.
    out = {n for n in map(_norm, names) if n and not n.isdigit() and n not in _NOT_COLUMNS}
    # Numbered ranges: "Op Stat1 to Op Stat3" also covers opstat2.
    for a, b in zip(map(_norm, names), map(_norm, names[1:])):
        ma, mb = re.fullmatch(r"(\D+)(\d+)", a), re.fullmatch(r"(\D+)(\d+)", b)
        if ma and mb and ma.group(1) == mb.group(1):
            out |= {f"{ma.group(1)}{i}" for i in range(int(ma.group(2)), int(mb.group(2)) + 1)}
    return out


library = Library()
