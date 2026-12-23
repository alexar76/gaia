#!/usr/bin/env python3
"""Delete superseded Open-Meteo chunks. `sync --past-days 2 --execute` does not (gaia/docker-compose.om-node.yml):
on 2026-12-22 the volume held 175 of them, 14 GB.

    open-meteo-prune.py ROOT [--days 14] [--keep 2] [--delete]

Only files named chunk_<number>.om directly in a variable's folder (ROOT/<model>/<variable>/) are considered. One goes
when nothing has written to it for --days days AND it is not among the --keep highest numbers of its folder, so a
variable whose downloads stopped keeps its newest data. Without --delete it only prints what it would remove.
"""

import argparse
import re
import sys
import time
from pathlib import Path

CHUNK = re.compile(r"^chunk_(\d+)\.om$")


def superseded(root: Path, days: float, keep: int, now: float) -> list[Path]:
    found = []
    for folder in sorted(p for p in root.glob("*/*") if p.is_dir() and not p.is_symlink()):
        chunks = [(int(m[1]), f) for f in folder.iterdir()
                  if (m := CHUNK.match(f.name)) and f.is_file() and not f.is_symlink()]
        chunks.sort(reverse=True)
        found += [f for _, f in chunks[keep:] if now - f.stat().st_mtime > days * 86400]
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path)
    ap.add_argument("--days", type=float, default=14)
    ap.add_argument("--keep", type=int, default=2)
    ap.add_argument("--delete", action="store_true")
    a = ap.parse_args(argv)
    if a.days < 3 or a.keep < 1:
        ap.error("--days must be at least 3 (the sync keeps 2 past days) and --keep at least 1")
    if not a.root.is_dir():
        print(f"{a.root} is not a folder", file=sys.stderr)
        return 1
    total = count = 0
    for f in superseded(a.root, a.days, a.keep, time.time()):
        size = f.stat().st_size
        if a.delete:
            f.unlink()
        else:
            print(f"{size:>12} {f.relative_to(a.root)}")
        total, count = total + size, count + 1
    print(f"{'deleted' if a.delete else 'would delete'} {count} files, {total / 1e9:.2f} GB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
