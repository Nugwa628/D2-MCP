"""search_code / read_code on a version branch: read from git, not the loaded default branch."""
import asyncio
import subprocess

import pytest

from d2mcp import d2moo


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def source(tmp_path):
    origin = tmp_path / "origin"
    (origin / "D2Game").mkdir(parents=True)
    _git(origin, "init", "-q", "-b", "main")
    (origin / "D2Game" / "Skills.cpp").write_text("int Whirlwind() {\n  return 100;\n}\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "1.00")
    _git(origin, "branch", "v1.00")
    _git(origin, "checkout", "-qb", "v1.07")
    (origin / "D2Game" / "Skills.cpp").write_text("int Whirlwind() {\n  // 1.07\n  return 107;\n}\n")
    _git(origin, "commit", "-qam", "1.07")
    cb = d2moo.CodeBase("t", "o/t", versions=("v1.00", "v1.07"))
    cb.clone_dir = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(cb.clone_dir)], check=True)
    subprocess.run(["git", "fetch", "-q", "origin", "+refs/heads/v1.07:refs/remotes/origin/v1.07",
                    "+refs/heads/v1.00:refs/remotes/origin/v1.00"], cwd=cb.clone_dir, check=True)
    return cb


def test_search_reads_the_version_branch(source):
    hits = source.version_search("v1.07", "return 107")
    assert [(h.path, h.line) for h in hits] == [("D2Game/Skills.cpp", 3)]
    assert source.version_search("v1.00", "return 107") == []
    assert source.version_search("v1.07", "whirlwind", "nomatch/") == []


def test_read_finds_the_file_by_its_name_and_links_the_branch(source):
    path, body, start, end, total = source.version_read("v1.07", "Skills.cpp", 2, 3)
    assert (path, start, end, total) == ("D2Game/Skills.cpp", 2, 3, 4)
    assert "// 1.07" in body and "return 107" in body
    assert source.version_url("v1.07", path, 2, 3).endswith("/blob/v1.07/D2Game/Skills.cpp#L2-L3")


def test_unknown_version_is_refused(source):
    with pytest.raises(ValueError, match="v1.00, v1.07"):
        source.version_search("v1.08", "x")


def test_restart_fetches_a_version_branch_added_since_the_last_update(source, tmp_path):
    source.versions = ("v1.00",)
    assert asyncio.run(source._missing_versions()) == []
    _git(tmp_path / "origin", "branch", "v1.08")
    source.versions = ("v1.00", "v1.08")
    assert asyncio.run(source._missing_versions()) == ["v1.08"]
    asyncio.run(source.load_local())
    assert asyncio.run(source._missing_versions()) == []
    assert source.version_search("v1.08", "return 107")
