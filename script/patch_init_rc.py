#!/usr/bin/env python3
"""Patch the Skyward init.rc for the Skyward-PID1 + OF16-GUI hybrid.

1. Point `service recovery` at /system/bin/of16_boot.sh.
2. Drop Skyward's legacy USB trigger sections and append the udon native
   configfs gadget configuration (init.recovery.usb.rc).

Usage:
  patch_init_rc.py <init.rc> <init.recovery.usb.rc>
"""
import sys


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    rc_path, usb_path = sys.argv[1], sys.argv[2]
    s = open(rc_path, encoding="utf-8").read()
    old = "service recovery /system/bin/recovery\n"
    new = "service recovery /system/bin/of16_boot.sh\n"
    if old not in s:
        raise RuntimeError(f"service recovery anchor not found in {rc_path}")
    s = s.replace(old, new, 1)

    out, cur = [], []

    def flush():
        if not cur:
            return
        hdr = cur[0].strip()
        drop = (
            hdr.startswith("on property:ro.boot.configfs=*")
            or hdr.startswith("on fs && property:sys.usb.configfs=")
            or (hdr.startswith("on fs") and any("usb-ffs" in l for l in cur))
            or hdr.startswith("on property:sys.usb.config=")
            or hdr.startswith("on property:init.svc.adbd=")
            or hdr.startswith("on property:ro.boot.usbcontroller=*")
        )
        if not drop:
            out.extend(cur)
        cur.clear()

    for line in s.splitlines(True):
        if line.startswith(("on ", "service ", "import ")):
            flush()
        cur.append(line)
    flush()

    usb = open(usb_path, encoding="utf-8").read()
    # Windows enumerates MTP + ADB reliably when MS OS descriptors are disabled
    # in recovery; the device tree enables them by default for the OS.
    usb = usb.replace("    write /config/usb_gadget/g1/os_desc/use 1\n",
                      "    write /config/usb_gadget/g1/os_desc/use 0\n")
    with open(rc_path, "w", encoding="utf-8") as f:
        f.write("".join(out) + "\n" + usb)
    print(f"Patched {rc_path}: service recovery -> of16_boot.sh, USB -> {usb_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
