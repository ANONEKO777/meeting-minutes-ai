"""Collect the license texts of the packages that end up inside the app of this computer's system.

build_app.py calls this. `installer/build/licenses/` gets one file for the Python packages, one for
the Rust crates and one for the packages in the web page, each read from the package itself as the
lock file installed it. THIRD-PARTY-NOTICES.md names what comes from elsewhere. A Python or web
package without a license text is an error. Many Rust crates carry none, so those are listed with
the license they declare and the address of their source.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
_LICENSE_FILE = re.compile(
    r"(licen[cs]e|copying|notice|copyright|thirdparty|authors)", re.IGNORECASE
)
_NOT_TEXT = {".py", ".pyc", ".pyi", ".rs", ".js", ".ts", ".html"}


class NoticeError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Package:
    name: str
    version: str
    license: str
    source: str
    files: tuple[Path, ...]


def _is_license(path: Path) -> bool:
    return _LICENSE_FILE.match(path.name) is not None and path.suffix.lower() not in _NOT_TEXT


def _output(*command: str | Path) -> str:
    return subprocess.run(
        [str(part) for part in command], cwd=ROOT, check=True, capture_output=True, encoding="utf-8"
    ).stdout


def python_packages() -> list[Package]:
    """What the backend depends on, as installed here, and PyInstaller, whose start program is in
    the app."""
    exported = _output(
        "uv", "export", "--locked", "--no-dev", "--no-emit-project", "--no-hashes", "--no-header"
    )
    named = set(re.findall(r"^([A-Za-z0-9._-]+)==", exported, re.MULTILINE)) | {"pyinstaller"}
    found: list[Package] = []
    for name in sorted(named):
        try:
            package = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # Only for another system.
        about = package.metadata
        files = [Path(str(package.locate_file(file))) for file in package.files or ()]
        found.append(
            Package(
                name,
                package.version,
                about["License-Expression"] or (about["License"] or "see below").splitlines()[0],
                f"https://pypi.org/project/{name}/{package.version}/",
                tuple(file for file in files if _is_license(file)),
            )
        )
    return found


def web_packages() -> list[Package]:
    app = ROOT / "app"
    lock: dict[str, Any] = json.loads((app / "package-lock.json").read_text(encoding="utf-8"))
    return [
        Package(
            place.removeprefix("node_modules/"),
            package["version"],
            package["license"],
            package["resolved"],
            tuple(file for file in sorted((app / place).iterdir()) if _is_license(file)),
        )
        for place, package in lock["packages"].items()
        if place and not (package.get("dev") or package.get("devOptional"))
    ]


def rust_packages(target: str) -> list[Package]:
    manifest = ROOT / "app" / "src-tauri" / "Cargo.toml"
    data: dict[str, Any] = json.loads(
        _output(
            "cargo", "metadata", "--locked", "--format-version", "1",
            "--filter-platform", target, "--manifest-path", manifest,
        )
    )  # fmt: skip
    linked = _linked(data["resolve"])
    return [
        Package(
            crate["name"],
            crate["version"],
            crate["license"] or "see below",
            crate["repository"] or f"https://crates.io/crates/{crate['name']}",
            tuple(
                f for f in sorted(Path(crate["manifest_path"]).parent.iterdir()) if _is_license(f)
            ),
        )
        for crate in sorted(data["packages"], key=lambda crate: (crate["name"], crate["version"]))
        if crate["id"] in linked and crate["source"] is not None
    ]


def _linked(resolve: Mapping[str, Any]) -> set[str]:
    """The crates reached without a build or test dependency."""
    nodes = {node["id"]: node for node in resolve["nodes"]}
    found: set[str] = set()
    waiting: list[str] = [resolve["root"]]
    while waiting:
        crate = waiting.pop()
        if crate in found:
            continue
        found.add(crate)
        waiting += [
            dependency["pkg"]
            for dependency in nodes[crate]["deps"]
            if any(kind["kind"] is None for kind in dependency["dep_kinds"])
        ]
    return found


def written(title: str, packages: Iterable[Package], *, all_have_texts: bool) -> str:
    """The packages, and each different text once with the packages it belongs to."""
    listed: list[str] = []
    owners: dict[str, list[str]] = {}
    without: list[str] = []
    for package in packages:
        name = f"{package.name} {package.version}"
        listed.append(f"{name}\n    {package.license}\n    {package.source}")
        for file in package.files:
            text = file.read_text(encoding="utf-8", errors="replace").strip()
            if file.is_file() and text:
                owners.setdefault(text.replace("\r\n", "\n"), []).append(name)
        if not package.files:
            without.append(name)
    if without and all_have_texts:
        raise NoticeError(f"{title}: no license text in {without}")
    line = "=" * 78
    texts = [
        f"{line}\n{', '.join(dict.fromkeys(names))}\n{line}\n{text}"
        for text, names in owners.items()
    ]
    return "\n\n".join([title, *listed, *texts]) + "\n"


def collect(target: str, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, title, packages, all_have_texts in (
        ("python-packages", "Python packages in the background service", python_packages(), True),
        ("web-packages", "Packages in the window's page", web_packages(), True),
        ("rust-crates", "Rust crates in the app's program", rust_packages(target), False),
    ):
        text = written(title, packages, all_have_texts=all_have_texts)
        (out / f"{name}.txt").write_text(text, encoding="utf-8")
        print(f"{name}.txt: {len(packages)} packages, {len(text):,} characters")
