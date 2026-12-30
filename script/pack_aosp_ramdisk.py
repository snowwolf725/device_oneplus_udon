#!/usr/bin/env python3
"""Repack an AOSP boot/recovery image preserving cpio metadata, with extra files.

Usage:
  pack_aosp_ramdisk.py <orig.img> <root_dir> <out_raw.img> [--inject dst=src:mode ...]
  [--avbtool PATH --key PATH --partition_size N --salt HEX --prop K=V ...]
"""
import argparse
import ctypes
import os
import struct
import subprocess
import sys

lib = ctypes.CDLL("liblz4.so.1")
lib.LZ4_compress_default.argtypes = [ctypes.c_char_p, ctypes.c_void_p,
                                     ctypes.c_int, ctypes.c_int]
lib.LZ4_compress_default.restype = ctypes.c_int
lib.LZ4_compressBound.argtypes = [ctypes.c_int]
lib.LZ4_compressBound.restype = ctypes.c_int

BLOCK = 8 * 1024 * 1024
MAGIC = 0x184C2102


def read_original_cpio(img):
    with open(img, "rb") as f:
        hdr = f.read(4096)
    assert hdr[:8] == b"ANDROID!"
    page = struct.unpack_from("<I", hdr, 36)[0] or 4096
    ver = struct.unpack_from("<I", hdr, 40)[0]
    if ver >= 3:
        rsize = struct.unpack_from("<I", hdr, 12)[0]
        offset = page
    else:
        ksize = struct.unpack_from("<I", hdr, 8)[0]
        rsize = struct.unpack_from("<I", hdr, 16)[0]
        offset = page + ((ksize + page - 1) // page) * page
    with open(img, "rb") as f:
        f.seek(offset)
        rdata = f.read(rsize)
    if rdata[:4] == struct.pack("<I", MAGIC):
        cpio = decompress_legacy(rdata)
    elif rdata[:2] == b"\x1f\x8b":
        import gzip
        cpio = gzip.decompress(rdata)
    else:
        cpio = rdata
    return hdr, page, ver, cpio


def decompress_legacy(data):
    out = bytearray()
    pos = 4
    while pos + 4 <= len(data):
        sz = struct.unpack_from("<I", data, pos)[0]
        if sz == 0:
            break
        pos += 4
        buf = ctypes.create_string_buffer(BLOCK)
        got = lib.LZ4_decompress_safe(data[pos:pos + sz], buf, sz, BLOCK)
        if got < 0:
            raise RuntimeError(f"LZ4 block failed at {pos}")
        out += buf.raw[:got]
        pos += sz
    return bytes(out)


def parse_cpio(cpio):
    entries = []
    pos = 0
    while pos + 110 <= len(cpio):
        if cpio[pos:pos + 6] not in (b"070701", b"070702"):
            raise RuntimeError(f"bad cpio magic at {pos}")
        h = cpio[pos:pos + 110]
        vals = [int(h[i:i + 8], 16) for i in range(6, 110, 8)]
        ino, mode, uid, gid, nlink, mtime, filesize, devmaj, devmin, rdevmaj, rdevmin, namesize, check = vals
        name = cpio[pos + 110:pos + 110 + namesize].rstrip(b"\0").decode("utf-8", "replace")
        ds = (pos + 110 + namesize + 3) & ~3
        body = cpio[ds:ds + filesize]
        pos = (ds + filesize + 3) & ~3
        if name == "TRAILER!!!":
            return entries, pos
        entries.append(dict(ino=ino, mode=mode, uid=uid, gid=gid, nlink=nlink,
                            mtime=mtime, devmaj=devmaj, devmin=devmin,
                            rdevmaj=rdevmaj, rdevmin=rdevmin, check=check,
                            name=name, body=body))
    raise RuntimeError("no TRAILER!!!")


def make_cpio(entries):
    out = bytearray()
    ino = 1
    for e in entries:
        name = e["name"].encode("utf-8")
        body = e["body"]
        fields = [ino, e["mode"], e["uid"], e["gid"], e["nlink"], e["mtime"],
                  len(body), e["devmaj"], e["devmin"], e["rdevmaj"], e["rdevmin"],
                  len(name) + 1, e["check"]]
        head = b"070701" + "".join(f"{v:08x}" for v in fields).encode("ascii")
        out += head + name + b"\0"
        while len(out) & 3:
            out += b"\0"
        out += body
        while len(out) & 3:
            out += b"\0"
        ino += 1
    fields = [ino, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 10, 0]
    out += b"070701" + "".join(f"{v:08x}" for v in fields).encode("ascii") + b"TRAILER!!!\0"
    while len(out) & 3:
        out += b"\0"
    return bytes(out)


def compress_legacy(cpio):
    out = bytearray(struct.pack("<I", MAGIC))
    n = 0
    for pos in range(0, len(cpio), BLOCK):
        chunk = cpio[pos:pos + BLOCK]
        cap = lib.LZ4_compressBound(len(chunk))
        buf = ctypes.create_string_buffer(cap)
        got = lib.LZ4_compress_default(chunk, buf, len(chunk), cap)
        if got <= 0 or got >= len(chunk):
            # Emit a valid LZ4 literal-only block for incompressible data.
            extra = len(chunk) - 15
            lit = bytearray(b"\xf0")
            lit += b"\xff" * (extra // 255)
            lit += bytes([extra % 255])
            lit += chunk
            print(f"  LZ4 block {n}: literal-only ({len(lit)}/{len(chunk)})")
            out += struct.pack("<I", len(lit)) + lit
        else:
            out += struct.pack("<I", got) + buf.raw[:got]
        n += 1
    return bytes(out), n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("img")
    ap.add_argument("root")
    ap.add_argument("out")
    ap.add_argument("--inject", action="append", default=[],
                    help="dst=src:octal_mode")
    ap.add_argument("--sync_root", action="store_true",
                    help="drop entries missing from root and add new root files")
    ap.add_argument("--avbtool")
    ap.add_argument("--key")
    ap.add_argument("--partition_size", type=int, default=104857600)
    ap.add_argument("--salt")
    ap.add_argument("--prop", action="append", default=[])
    ap.add_argument("--rollback_index", type=int, default=1)
    ap.add_argument("--rollback_index_location", type=int, default=0)
    args = ap.parse_args()

    hdr, page, ver, cpio = read_original_cpio(args.img)
    entries, end = parse_cpio(cpio)
    print(f"orig cpio: {len(entries)} entries, {end} bytes")

    # Rebuild bodies from extracted root (preserving original metadata)
    if args.sync_root:
        import stat
        entries = [e for e in entries
                   if os.path.lexists(os.path.join(args.root, e["name"]))]
        by_name = {e["name"]: e for e in entries}
        for dirpath, dirnames, filenames in os.walk(args.root, followlinks=False):
            for nm in dirnames + filenames:
                full = os.path.join(dirpath, nm)
                rel = os.path.relpath(full, args.root).replace(os.sep, "/")
                if rel in by_name:
                    continue
                st = os.lstat(full)
                if stat.S_ISLNK(st.st_mode):
                    mode, body = 0o120777, os.readlink(full).encode("utf-8")
                elif stat.S_ISDIR(st.st_mode):
                    mode, body = 0o040755, b""
                elif stat.S_ISREG(st.st_mode):
                    mode = 0o100000 | (st.st_mode & 0o777)
                    with open(full, "rb") as f:
                        body = f.read()
                else:
                    continue
                ne = dict(ino=0, mode=mode, uid=0, gid=0, nlink=1, mtime=0,
                          devmaj=0, devmin=0, rdevmaj=0, rdevmin=0, check=0,
                          name=rel, body=body)
                entries.append(ne)
                by_name[rel] = ne
        print(f"synced root: {len(entries)} entries")
    else:
        by_name = {}
    for e in entries:
        p = os.path.join(args.root, e["name"])
        # Preserve original cpio permission bits: extracted roots may have lost
        # exec bits, so forcing st_mode would turn /system/bin/init into 0644.
        if os.path.islink(p):
            e["mode"] = 0o120000 | (e["mode"] & 0o777)
            e["body"] = os.readlink(p).encode("utf-8")
        elif os.path.isdir(p):
            root_perm = os.lstat(p).st_mode & 0o7777
            orig_perm = e["mode"] & 0o7777
            perm = root_perm if (root_perm & 0o111) or not (orig_perm & 0o111) else orig_perm
            e["mode"] = 0o040000 | perm
            e["body"] = b""
        elif os.path.isfile(p):
            root_perm = os.lstat(p).st_mode & 0o7777
            orig_perm = e["mode"] & 0o7777
            perm = root_perm if (root_perm & 0o111) or not (orig_perm & 0o111) else orig_perm
            e["mode"] = 0o100000 | perm
            with open(p, "rb") as f:
                e["body"] = f.read()
        by_name[e["name"]] = e

    injected = []
    for spec in args.inject:
        dst, rest = spec.split("=", 1)
        src, mode_s = rest.rsplit(":", 1)
        mode = 0o100000 | int(mode_s, 8)  # regular file type + permission bits
        with open(src, "rb") as f:
            body = f.read()
        e = dict(ino=0, mode=mode, uid=0, gid=0, nlink=1, mtime=0,
                 devmaj=0, devmin=0, rdevmaj=0, rdevmin=0, check=0,
                 name=dst.lstrip("/"), body=body)
        # Ensure parent directory entries exist in the cpio (kernel init unpacks
        # cpio literally and will not create missing parents).
        parts = e["name"].split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dname = "/".join(parts[:i])
            if dname not in by_name:
                de = dict(ino=0, mode=0o040755, uid=0, gid=0, nlink=2, mtime=0,
                          devmaj=0, devmin=0, rdevmaj=0, rdevmin=0, check=0,
                          name=dname, body=b"")
                entries.append(de)
                by_name[dname] = de
                print(f"ADDED_DIR {dname}")
        if e["name"] in by_name:
            idx = next(i for i, x in enumerate(entries) if x["name"] == e["name"])
            entries[idx] = e
            print(f"REPLACED {e['name']} ({len(body)} bytes, mode {mode:o})")
        else:
            entries.append(e)
            print(f"ADDED    {e['name']} ({len(body)} bytes, mode {mode:o})")
        by_name[e["name"]] = e
        injected.append(e)

    new_cpio = make_cpio(entries)
    rdata, nblk = compress_legacy(new_cpio)
    print(f"new cpio: {len(new_cpio)} bytes, LZ4 legacy: {len(rdata)} bytes in {nblk} blocks")

    out_hdr = bytearray(hdr)
    if ver >= 3:
        struct.pack_into("<I", out_hdr, 12, len(rdata))
    else:
        struct.pack_into("<I", out_hdr, 16, len(rdata))
    body = bytes(out_hdr) + rdata
    pad = (-len(body)) % page
    raw = body + b"\0" * pad
    with open(args.out, "wb") as f:
        f.write(raw)
    print(f"raw bootimg: {len(raw)} bytes -> {args.out}")

    if args.avbtool:
        cmd = [args.avbtool, "add_hash_footer", "--image", args.out,
               "--partition_size", str(args.partition_size),
               "--partition_name", "recovery",
               "--key", args.key,
               "--algorithm", "SHA256_RSA4096",
               "--rollback_index", str(args.rollback_index),
               "--rollback_index_location", str(args.rollback_index_location)]
        if args.salt:
            cmd += ["--salt", args.salt]
        for p in args.prop:
            cmd += ["--prop", p]
        subprocess.run(cmd, check=True)
        print(f"AVB signed: {os.path.getsize(args.out)} bytes")


if __name__ == "__main__":
    main()
