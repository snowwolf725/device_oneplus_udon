#!/usr/bin/env python3
"""Unpack AOSP legacy-LZ4 boot/recovery ramdisk (header v3/v4) to a directory."""
import ctypes, os, struct, sys

lib = ctypes.CDLL("liblz4.so.1")
lib.LZ4_decompress_safe.argtypes = [ctypes.c_char_p, ctypes.c_void_p,
                                    ctypes.c_int, ctypes.c_int]
lib.LZ4_decompress_safe.restype = ctypes.c_int

OUT_MAX = 8 * 1024 * 1024


def decompress_legacy(data):
    assert data[:4] == b"\x02\x21\x4c\x18", "not LZ4 legacy magic"
    out = bytearray()
    pos = 4
    n = 0
    while pos + 4 <= len(data):
        sz = struct.unpack_from("<I", data, pos)[0]
        if sz == 0:
            break
        pos += 4
        buf = ctypes.create_string_buffer(OUT_MAX)
        got = lib.LZ4_decompress_safe(data[pos:pos + sz], buf, sz, OUT_MAX)
        if got < 0:
            raise RuntimeError(f"LZ4 block {n} failed at {pos}: {got}")
        out += buf.raw[:got]
        pos += sz
        n += 1
    return bytes(out), n


def parse_cpio(data, outdir):
    pos = 0
    count = 0
    os.makedirs(outdir, exist_ok=True)
    while pos + 110 <= len(data):
        if data[pos:pos + 6] not in (b"070701", b"070702"):
            raise RuntimeError(f"bad cpio magic at {pos}: {data[pos:pos+16]!r}")
        hdr = data[pos:pos + 110]
        namesize = int(hdr[94:102], 16)
        filesize = int(hdr[54:62], 16)
        mode = int(hdr[14:22], 16)
        name = data[pos + 110:pos + 110 + namesize].rstrip(b"\0").decode("utf-8", "replace")
        data_start = pos + 110 + namesize
        data_start = (data_start + 3) & ~3
        body = data[data_start:data_start + filesize]
        next_pos = data_start + filesize
        next_pos = (next_pos + 3) & ~3
        if name == "TRAILER!!!":
            return pos, count
        target = os.path.join(outdir, name)
        ftype = mode & 0o170000
        if ftype == 0o040000:  # directory
            os.makedirs(target, exist_ok=True)
            os.chmod(target, mode & 0o7777)
        elif ftype == 0o120000:  # symlink
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if os.path.lexists(target):
                os.unlink(target)
            os.symlink(body.decode("utf-8", "replace"), target)
        elif mode & 0o100000:  # regular file
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(body)
            os.chmod(target, mode & 0o7777)
        count += 1
        pos = next_pos
    raise RuntimeError("no TRAILER!!! found")


def main():
    img, outdir = sys.argv[1], sys.argv[2]
    with open(img, "rb") as f:
        hdr = f.read(4096)
    assert hdr[:8] == b"ANDROID!"
    page = struct.unpack_from("<I", hdr, 36)[0] or 4096
    ver = struct.unpack_from("<I", hdr, 40)[0]
    if ver >= 3:
        rsize = struct.unpack_from("<I", hdr, 12)[0]
        offset = page
    else:
        rsize = struct.unpack_from("<I", hdr, 16)[0]
        offset = page + (struct.unpack_from("<I", hdr, 8)[0] + page - 1) // page * page
    with open(img, "rb") as f:
        f.seek(offset)
        rdata = f.read(rsize)
    if rdata[:4] == b"\x02\x21\x4c\x18":
        cpio, n = decompress_legacy(rdata)
        print(f"LZ4 legacy: {n} blocks -> {len(cpio)} bytes cpio")
    elif rdata[:2] == b"\x1f\x8b":
        import gzip
        cpio = gzip.decompress(rdata)
        print(f"gzip -> {len(cpio)} bytes cpio")
    else:
        cpio = rdata
        print(f"raw cpio {len(cpio)} bytes")
    end, count = parse_cpio(cpio, outdir)
    print(f"cpio entries: {count}, trailer at {end}, outdir={outdir}")


if __name__ == "__main__":
    main()
