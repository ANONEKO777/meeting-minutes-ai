"""Ask every download address in `registry.json` for its size, hash and contents, over the network.

    uv run python -m tests.manager.check_registry

Needs the GitHub CLI. Nothing is saved. A large file is asked for a few bytes only. A zip gives its
list of files from its end. A tar.gz gives its unpacked size from its end, and names from its first
24 MB. That is most of the four minutes it takes. A tar.bz2 is read whole.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache

from backend.manager.registry import Asset, File, load

AGENT = {"User-Agent": "registry-check/1"}
TAR_PREFIX = 24 << 20


class RemoteFile(io.RawIOBase):
    """A file on a server, read by ranges, so `zipfile` can read the end of a large archive."""

    def __init__(self, url: str) -> None:
        self._url, self._at = url, 0
        with urllib.request.urlopen(self._request(0, 0), timeout=60) as reply:
            self.size = int(reply.headers["Content-Range"].rpartition("/")[2])

    def _request(self, first: int, last: int) -> urllib.request.Request:
        return urllib.request.Request(
            self._url, headers={**AGENT, "Range": f"bytes={first}-{last}"}
        )

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = 0) -> int:
        self._at = offset + (0, self._at, self.size)[whence]
        return self._at

    def read(self, size: int = -1) -> bytes:
        last = self.size - 1 if size < 0 else min(self._at + size, self.size) - 1
        if last < self._at:
            return b""
        with urllib.request.urlopen(self._request(self._at, last), timeout=120) as reply:
            data = reply.read()
        self._at += len(data)
        return data


def published_sha256(url: str) -> str | None:
    """Hugging Face names a large file's hash in a header. A GitHub release has it in its API."""
    if url.startswith("https://huggingface.co/"):

        class Stay(urllib.request.HTTPRedirectHandler):
            def http_error_302(self, req: object, fp: object, code: int, msg: str, headers: object):  # type: ignore[override]
                return fp

        request = urllib.request.Request(url, headers=AGENT, method="HEAD")
        with urllib.request.build_opener(Stay).open(request, timeout=60) as reply:
            return (reply.headers.get("X-Linked-Etag") or "").strip('"') or None
    release = re.fullmatch(
        r"https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([^/]+)", url
    )
    if release is None:
        return None
    repository, tag, name = release.groups()
    return release_digests(repository, tag)[name].removeprefix("sha256:")


@cache
def release_digests(repository: str, tag: str) -> dict[str, str]:
    """Asked through `gh`, because GitHub answers few questions an hour without a sign-in."""
    command = ["gh", "api", f"repos/{repository}/releases/tags/{tag}"]
    release = json.loads(subprocess.run(command, capture_output=True, check=True).stdout)
    return {asset["name"]: asset["digest"] for asset in release["assets"]}


def contents(file: File, remote: RemoteFile) -> tuple[int, set[str]]:
    """The unpacked size of an archive, and the names that could be read from it."""
    if file.name.endswith(".zip"):
        with zipfile.ZipFile(remote) as archive:  # pyright: ignore[reportArgumentType]
            return sum(i.file_size for i in archive.infolist()), set(archive.namelist())
    if file.name.endswith(".tar.bz2"):
        request = urllib.request.Request(file.url, headers=AGENT)
        with (
            urllib.request.urlopen(request, timeout=120) as reply,
            tarfile.open(fileobj=reply, mode="r|bz2") as archive,
        ):
            entries = [(entry.name, entry.size) for entry in archive]
        return sum(size for _, size in entries), {name for name, _ in entries}
    remote.seek(-4, io.SEEK_END)
    unpacked = int.from_bytes(remote.read(4), "little")
    remote.seek(0)
    start = zlib.decompressobj(31).decompress(remote.read(TAR_PREFIX))
    names: set[str] = set()
    try:
        with tarfile.open(fileobj=io.BytesIO(start), mode="r|") as archive:
            for entry in archive:
                names.add(entry.name.removeprefix("./"))
    except tarfile.ReadError:
        pass
    return unpacked, names


@dataclass(frozen=True)
class Finding:
    ok: bool
    text: str


def check(asset: Asset, file: File) -> Finding:
    remote = RemoteFile(file.url)
    size_ok = remote.size == file.size_bytes
    published = published_sha256(file.url)
    parts = [
        f"size {'ok' if size_ok else f'is {remote.size}'}",
        "hash not published" if published is None else f"hash {published == file.sha256}",
    ]
    ok = size_ok and published in (None, file.sha256)
    if file.is_archive:
        unpacked, names = contents(file, remote)
        found = [path for path in asset.paths if path in names]
        folders = {name.split("/")[0] for name in names}
        unpacked_ok = unpacked == file.unpacked_bytes
        ok = ok and unpacked_ok and (bool(found) or asset.paths[0].split("/")[0] in folders)
        parts.append(f"unpacked {'ok' if unpacked_ok else f'is {unpacked}'}")
        parts.append(f"holds {found or sorted(folders)}")
    return Finding(ok, f"{'ok ' if ok else 'BAD'} {asset.id} {file.name}: {', '.join(parts)}")


def main() -> int:
    jobs = [(asset, file) for asset in load().assets for file in asset.files]
    with ThreadPoolExecutor(4) as pool:
        findings = list(pool.map(check, *zip(*jobs, strict=True)))
    print("\n".join(finding.text for finding in findings))
    return 0 if all(finding.ok for finding in findings) else 1


if __name__ == "__main__":
    sys.exit(main())
