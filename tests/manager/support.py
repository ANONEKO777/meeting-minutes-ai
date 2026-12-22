"""A small file server that can cut, refuse and slow down, and assets that point at it."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import lzma
import random
import tarfile
import threading
import time
import zipfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend.manager.download import Patience
from backend.manager.platforms import Platform
from backend.manager.registry import Device, File, Kind, License, Model, Runtime

QUICK = Patience(tries=3, first_wait_s=0.01, longest_wait_s=0.02, silence_s=5, held_folder_s=1)
MIT = (License(name="MIT", url="https://example.invalid/LICENSE"),)
_PIECE = 64 * 1024


def blob(size: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(size)


def zip_of(entries: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo("placeholder")
            info.filename = name
            archive.writestr(info, data)
    return out.getvalue()


def tar_of(*entries: tuple[tarfile.TarInfo, bytes], compression: str = "gz") -> bytes:
    out = io.BytesIO()
    pack = {"gz": gzip.compress, "bz2": bz2.compress, "xz": lzma.compress}[compression]
    with tarfile.open(fileobj=out, mode="w") as archive:
        for info, data in entries:
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return pack(out.getvalue())


def tar_entry(
    name: str,
    data: bytes = b"",
    *,
    mode: int = 0o644,
    kind: bytes = tarfile.REGTYPE,
    link: str = "",
) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.mode, info.type, info.linkname = mode, kind, link
    return info, data


@dataclass
class Server:
    port: int = 0
    files: dict[str, bytes] = field(default_factory=dict[str, bytes])
    ranges: list[tuple[str, str | None]] = field(default_factory=list[tuple[str, "str | None"]])
    """Every request: the name of the file and its `Range` header."""
    cuts: list[int] = field(default_factory=list[int])
    """Close the connection after so many bytes, once for each number."""
    refusals: list[int] = field(default_factory=list[int])
    """Answer with these HTTP statuses first."""
    ignores_ranges: bool = False
    pause_s: float = 0.0
    """After each 64 KiB."""

    def file(
        self, name: str, data: bytes, *, unpacked: int | None = None, sha256: str | None = None
    ) -> File:
        self.files[name] = data
        return File(
            name=name,
            url=f"http://127.0.0.1:{self.port}/{name}",
            sha256=sha256 or hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            unpacked_bytes=unpacked,
        )


@contextmanager
def serve() -> Generator[Server]:
    server = Server()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            name, asked = self.path.lstrip("/"), self.headers.get("Range")
            server.ranges.append((name, asked))
            if server.refusals:
                self.send_error(server.refusals.pop(0))
                return
            if name not in server.files:
                self.send_error(404)
                return
            data = server.files[name]
            start = 0
            if asked and not server.ignores_ranges:
                start = int(asked.removeprefix("bytes=").rstrip("-"))
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            end = min(len(data), start + server.cuts.pop(0)) if server.cuts else len(data)
            try:
                for at in range(start, end, _PIECE):
                    self.wfile.write(data[at : min(at + _PIECE, end)])
                    time.sleep(server.pause_s)
            except OSError:
                pass
            self.close_connection = True

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.port = http.server_address[1]
    threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True).start()
    try:
        yield server
    finally:
        http.shutdown()
        http.server_close()


def model(asset_id: str, *files: File, kind: Kind = Kind.ASR, engine: str | None = None) -> Model:
    return Model(
        id=asset_id,
        name=asset_id,
        purpose="測試",
        version="1",
        platforms=tuple(Platform),
        licenses=MIT,
        files=files,
        paths=tuple(file.name for file in files),
        kind=kind,
        engine=engine,
        memory_mib=None,
    )


def runtime(
    asset_id: str,
    *files: File,
    paths: tuple[str, ...],
    engine: str = "whispercpp",
    backend: Device = Device.CPU,
    platforms: tuple[Platform, ...] = tuple(Platform),
) -> Runtime:
    return Runtime(
        id=asset_id,
        name=asset_id,
        purpose="測試",
        version="1",
        platforms=platforms,
        licenses=MIT,
        files=files,
        paths=paths,
        engine=engine,
        backend=backend,
        min_driver=None,
    )
