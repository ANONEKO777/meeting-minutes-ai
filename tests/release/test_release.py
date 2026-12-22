"""What a release is made of, checked without building one."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scripts.release import minisign, release_files, sources, version
from scripts.release.build_app import glibc_versions

ROOT = Path(__file__).parents[2]
RELEASE = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")


@pytest.fixture
def copies(tmp_path: Path) -> Path:
    """The files that hold the version, in a folder that a test may change."""
    for name in {name for name, _ in version.COPIES}:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    return tmp_path


def test_every_copy_of_the_version_agrees() -> None:
    assert version.check(ROOT)


def test_a_new_version_reaches_every_copy_and_fits_only_its_own_tag(copies: Path) -> None:
    version.write(copies, "9.8.7")
    assert {found for _, found in version.read(copies)} == {"9.8.7"}
    assert version.check(copies, "v9.8.7") == "9.8.7"
    with pytest.raises(version.VersionError):
        version.check(copies, "v9.8.6")


def test_a_copy_that_was_forgotten_is_named(copies: Path) -> None:
    cargo = copies / "app/src-tauri/Cargo.toml"
    text = cargo.read_text(encoding="utf-8")
    cargo.write_text(re.sub(r'(?m)^version = "[^"]+"', 'version = "9.9.9"', text, count=1))
    with pytest.raises(version.VersionError, match="Cargo.toml"):
        version.check(copies)


def test_the_page_names_the_files_of_its_version() -> None:
    page = release_files.page("1.2.3", "新功能\n")
    assert page.startswith("新功能\n")
    assert "$" not in page
    for name in release_files.built("1.2.3") - {release_files.updates("1.2.3")["darwin-aarch64"]}:
        assert name in page


def test_a_folder_with_a_missing_or_a_strange_file_is_refused(tmp_path: Path) -> None:
    names = release_files.built("1.2.3")
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    release_files.expect_files(tmp_path, names)
    (tmp_path / "debug.log").write_bytes(b"x")
    with pytest.raises(release_files.ReleaseError, match=r"debug\.log"):
        release_files.expect_files(tmp_path, names)
    (tmp_path / "debug.log").unlink()
    gone = sorted(names)[0]
    (tmp_path / gone).unlink()
    with pytest.raises(release_files.ReleaseError, match=re.escape(gone)):
        release_files.expect_files(tmp_path, names)


def test_what_is_no_signature_is_refused() -> None:
    with pytest.raises(minisign.SignatureError):
        minisign.verify(b"data", "bm90IGEgc2lnbmF0dXJl", "bm90IGEga2V5", "1.2.3")


def test_every_overlay_takes_files_that_are_in_the_repository_or_that_the_build_makes() -> None:
    for system in ("windows", "macos", "linux"):
        overlay = json.loads((ROOT / "installer" / f"{system}.conf.json").read_text("utf-8"))
        named = re.findall(r'"(\.\./\.\./[^"]+)"', json.dumps(overlay))
        assert named
        for name in named:
            path = (ROOT / "app" / "src-tauri" / name).resolve()
            assert path.is_relative_to(ROOT / "installer" / "build") or path.is_file(), name


def test_only_the_signing_reads_a_secret_and_only_the_draft_may_write() -> None:
    jobs = dict(
        re.findall(r"^  ([\w-]+):\n((?:    .*\n|\n)+)", RELEASE.split("\njobs:\n")[1], re.M)
    )
    assert set(jobs) == {"version", "tests", "installers", "rehearse", "sign", "draft"}
    assert [name for name, text in jobs.items() if "secrets." in text] == ["sign"]
    assert [name for name, text in jobs.items() if ": write" in text] == ["draft"]
    for name in ("sign", "draft"):
        assert "    if: github.ref_type == 'tag'\n" in jobs[name]
    assert "environment:" in jobs["sign"]
    assert "--ignore-scripts" in RELEASE and "npm ci\n" not in jobs["sign"]


def test_the_newest_glibc_a_program_asks_for_is_read() -> None:
    table = "0 DF *UND* 0 (GLIBC_2.2.5) free\n0 DF *UND* 0 (GLIBC_2.34) pthread_create\n"
    assert glibc_versions(table) == ["2.2.5", "2.34"]


def test_the_files_of_an_ubuntu_source_package_are_read_with_their_hashes() -> None:
    dsc = (
        "Format: 3.0 (quilt)\nChecksums-Sha256:\n"
        f" {'a' * 64} 10 glib_1.orig.tar.xz\n {'b' * 64} 20 glib_1-1.debian.tar.xz\n"
        "Files:\n 0123 10 glib_1.orig.tar.xz\n"
    )
    assert sorted(sources.files_of(dsc)) == sorted(
        [("glib_1.orig.tar.xz", "a" * 64), ("glib_1-1.debian.tar.xz", "b" * 64)]
    )
