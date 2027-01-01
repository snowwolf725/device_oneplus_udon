#!/usr/bin/env python3
"""Compute the DT_NEEDED shared-library closure of one or more ELF binaries.

Usage:
  elf_closure.py <libdir> <binary> [binary ...]

Prints a summary followed by one indented line per library name, e.g.:
  closure libs 105 size MB 25.3
  missing []
    libc.so
    ...
"""
import os
import re
import shutil
import subprocess
import sys


def find_readelf():
    candidates = [
        os.environ.get("READELF", ""),
        "/home/snowwolf725/android-ndk-r30/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf",
        shutil.which("llvm-readelf"),
        shutil.which("readelf"),
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise RuntimeError("llvm-readelf / readelf not found (set READELF=...)")


def needed(readelf, path):
    try:
        out = subprocess.check_output([readelf, "-d", path], text=True,
                                      stderr=subprocess.DEVNULL)
    except Exception:
        return []
    return re.findall(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]", out)


def main():
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    libdir, binaries = sys.argv[1], sys.argv[2:]
    readelf = find_readelf()
    seen = set()
    queue = list(binaries)
    while queue:
        p = queue.pop()
        for n in needed(readelf, p):
            if n in seen:
                continue
            seen.add(n)
            cand = os.path.join(libdir, n)
            if os.path.isfile(cand) and not os.path.islink(cand):
                queue.append(cand)
    missing = []
    total = 0
    for n in sorted(seen):
        p = os.path.join(libdir, n)
        if os.path.isfile(p) and not os.path.islink(p):
            total += os.path.getsize(p)
        elif not os.path.lexists(p):
            missing.append(n)
    print("closure libs", len(seen), "size MB", round(total / 1048576, 1))
    print("missing", missing)
    for n in sorted(seen):
        print(" ", n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
