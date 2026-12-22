"""Download one large file over several connections, resuming finished parts after a stop.

python fetch_ranges.py OUT --size BYTES --connections 12 URL [URL ...]

Every URL must serve the same bytes. Parts are spread over the URLs.
"""

from __future__ import annotations

import argparse
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PART = 32 * 2**20


def fetch(url: str, start: int, end: int, target: Path) -> None:
    if target.exists() and target.stat().st_size == end - start:
        return
    for attempt in range(8):
        try:
            headers = {"Range": f"bytes={start}-{end - 1}", "User-Agent": "range-fetch/1"}
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=60
            ) as reply:
                if reply.status != 206:
                    raise OSError(f"expected 206, got {reply.status}")
                data = reply.read()
            if len(data) != end - start:
                raise OSError(f"short part: {len(data)}")
            target.write_bytes(data)
            return
        except OSError as error:
            print(f"{target.name} attempt {attempt}: {error}", flush=True)
            time.sleep(2**attempt)
    raise SystemExit(f"{target.name} failed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--size", type=int, required=True)
    parser.add_argument("--connections", type=int, default=12)
    options = parser.parse_args()

    parts_dir = options.out.with_name(options.out.name + ".parts")
    parts_dir.mkdir(parents=True, exist_ok=True)
    starts = range(0, options.size, PART)
    parts = [parts_dir / f"{index:05d}" for index in range(len(starts))]
    with ThreadPoolExecutor(options.connections) as pool:
        jobs = [
            pool.submit(
                fetch,
                options.urls[index % len(options.urls)],
                start,
                min(start + PART, options.size),
                parts[index],
            )
            for index, start in enumerate(starts)
        ]
        for done, job in enumerate(jobs, 1):
            job.result()
            if done % 10 == 0:
                print(f"{done}/{len(jobs)}", flush=True)
    with options.out.open("wb") as out:
        for part in parts:
            out.write(part.read_bytes())
    if options.out.stat().st_size != options.size:
        raise SystemExit("size mismatch")
    for part in parts:
        part.unlink()
    parts_dir.rmdir()
    print("complete", flush=True)


if __name__ == "__main__":
    main()
