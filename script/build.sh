#!/usr/bin/env bash
# Convert a freshly compiled PBRP 16 image (pbrp_16/build.sh) into a
# Skyward-PID1 hybrid recovery that decrypts /data (dm-inlinecrypt) and boots
# the PBRP 16 TWRP GUI.
#
# Usage:
#   ./build.sh <PBRP_16的image> <skyward的 image> [-o OUTPUT.img] [--keep]
#
# The first argument supplies the kernel, boot header v4, cmdline and the PBRP16
# userspace (linker64 / recovery / libminuitwrp.so / ELF library closure).
# The second argument supplies the Skyward Android 12 PID1 init chain.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SALT="${AVB_SALT:-15f12b9cb081949c8e5e3ba987078e4a4aad76a67d9e4c6143bd593350741618}"
PARTITION_SIZE=104857600
TAG="${HYBRID_TAG:-pbrp-sky-pid1-gui}"

usage() {
    cat <<EOF
Usage: $(basename "$0") <PBRP_16的image> <skyward的 image> [-o OUTPUT.img] [--keep]

  <PBRP_16的image>     freshly compiled PBRP 16 recovery.img (pbrp_16/build.sh)
  <skyward的 image>    Skyward recovery.img for udon / CPH2487
  -o, --output FILE    output image (default: <PBRP16_dir>/<PBRP16_stem>-hybrid.img)
  --keep               keep the temporary work directory
  -h, --help           show this help

Environment overrides: AVBTOOL, READELF, AVB_SALT, HYBRID_TAG
EOF
}

OF16_IMG=""
SKY_IMG=""
OUT=""
KEEP=0
while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        -o|--output) shift; OUT="${1:-}" ;;
        --keep) KEEP=1 ;;
        -*)
            echo "ERROR: unknown option $1" >&2
            usage >&2
            exit 2
            ;;
        *)
            if [ -z "$OF16_IMG" ]; then
                OF16_IMG="$1"
            elif [ -z "$SKY_IMG" ]; then
                SKY_IMG="$1"
            else
                echo "ERROR: unexpected positional argument: $1" >&2
                usage >&2
                exit 2
            fi
            ;;
    esac
    shift
done

if [ -z "$OF16_IMG" ] || [ -z "$SKY_IMG" ]; then
    echo "ERROR: both <PBRP_16的image> and <skyward的 image> are required." >&2
    usage >&2
    exit 2
fi
for f in "$OF16_IMG" "$SKY_IMG"; do
    [ -f "$f" ] || { echo "ERROR: image not found: $f" >&2; exit 1; }
done

# ---------- locate host tools ----------
command -v python3 >/dev/null || { echo "ERROR: python3 is required" >&2; exit 1; }
if [ -z "${AVBTOOL:-}" ]; then
    for c in \
        "${ANDROID_BUILD_TOP:-}/out/host/linux-x86/bin/avbtool" \
        /home/snowwolf725/pbrp_16/out/host/linux-x86/bin/avbtool \
        /home/snowwolf725/orangefox_16/out/host/linux-x86/bin/avbtool; do
        [ -x "$c" ] && AVBTOOL="$c" && break
    done
fi
if [ -z "${AVBTOOL:-}" ]; then
    AVBTOOL="$(command -v avbtool || true)"
fi
[ -n "$AVBTOOL" ] && [ -x "$AVBTOOL" ] || { echo "ERROR: avbtool not found (set AVBTOOL=...)" >&2; exit 1; }

for dep in unpack_aosp_ramdisk.py pack_aosp_ramdisk.py elf_closure.py patch_init_rc.py \
           of16_boot.sh skyward-recovery nsprop device.toml init.recovery.usb.rc; do
    [ -f "$SCRIPT_DIR/$dep" ] || { echo "ERROR: missing companion file: $SCRIPT_DIR/$dep" >&2; exit 1; }
done

if [ -z "$OUT" ]; then
    OF16_DIR="$(cd "$(dirname "$OF16_IMG")" && pwd)"
    OF16_STEM="$(basename "$OF16_IMG")"
    OF16_STEM="${OF16_STEM%.img}"
    OUT="$OF16_DIR/${OF16_STEM}-hybrid.img"
fi
mkdir -p "$(dirname "$OUT")"

WORK="$(mktemp -d /tmp/of16-hybrid.XXXXXX)"
cleanup() {
    if [ "$KEEP" -eq 1 ]; then
        echo "Work directory kept: $WORK"
    else
        rm -rf "$WORK"
    fi
}
trap cleanup EXIT

OF16_ROOT="$WORK/of16"
SKY_ROOT="$WORK/sky"
STAGE="$WORK/stage"

echo "=== [1/7] unpack images ==="
python3 "$SCRIPT_DIR/unpack_aosp_ramdisk.py" "$OF16_IMG" "$OF16_ROOT"
python3 "$SCRIPT_DIR/unpack_aosp_ramdisk.py" "$SKY_IMG" "$SKY_ROOT"
for req in "$OF16_ROOT/system/bin/recovery" "$OF16_ROOT/system/bin/linker64" \
           "$OF16_ROOT/system/bin/minadbd" "$SKY_ROOT/system/bin/init" \
           "$SKY_ROOT/system/etc/init/hw/init.rc"; do
    [ -e "$req" ] || { echo "ERROR: missing expected file in ramdisk: $req" >&2; exit 1; }
done

echo "=== [2/7] stage PBRP16 /of16/system view (linker64 + recovery + ELF closure) ==="
mkdir -p "$STAGE/of16/system/bin" "$STAGE/of16/system/lib64"
cp -a "$OF16_ROOT/system/etc" "$STAGE/of16/system/etc"
cp -a "$OF16_ROOT/system/bin/recovery" "$STAGE/of16/system/bin/recovery"
cp -a "$OF16_ROOT/system/bin/linker64" "$STAGE/of16/system/bin/linker64"
# of16_boot.sh calls nsprop twice inside the child namespace; the second call
# happens after /system is rebound to /of16/system, so nsprop must exist there.
cp -a "$SCRIPT_DIR/nsprop" "$STAGE/of16/system/bin/nsprop"
for t in minadbd fsck.f2fs e2fsck make_f2fs mke2fs toybox sh logcat resetprop; do
    [ -e "$OF16_ROOT/system/bin/$t" ] && cp -a "$OF16_ROOT/system/bin/$t" "$STAGE/of16/system/bin/"
done
# foxstart.sh (/sbin/foxstart.sh, shebang #!/system/bin/sh) and
# TWFunc::Set_Sbin_Dir_Executable_Flags() ("chmod 0755 /sbin/*") execute after
# of16_boot.sh rebinds /system to /of16/system. Carry over the full toybox /
# toolbox applet set (especially chmod, grep, sed, cut, getprop, ...) plus
# small standalone utilities from PBRP16 /system/bin, otherwise those calls
# fail with 127 and /sbin/foxstart.sh fails with error 126.
for p in "$OF16_ROOT/system/bin/"*; do
    base="$(basename "$p")"
    case "$base" in
        recovery|linker64|sh|adbd|fastbootd|charger|fox|init|minadbd) continue ;;
    esac
    if [ -L "$p" ]; then
        tgt="$(readlink "$p")"
        case "$tgt" in
            /*|init|linker64|mke2fs|ziptool|pigz) continue ;;
        esac
        cp -a "$p" "$STAGE/of16/system/bin/"
    elif [ -f "$p" ] && [ "$(stat -c %s "$p")" -lt 1048576 ]; then
        cp -a "$p" "$STAGE/of16/system/bin/"
    fi
done

# DT_NEEDED closure of recovery + minadbd against the OF16 library directory.
python3 "$SCRIPT_DIR/elf_closure.py" "$OF16_ROOT/system/lib64" \
    "$OF16_ROOT/system/bin/recovery" "$OF16_ROOT/system/bin/minadbd" > "$WORK/closure.txt"
head -3 "$WORK/closure.txt"
N_LIBS=0
while read -r lib _; do
    p="$OF16_ROOT/system/lib64/$lib"
    if [ -f "$p" ] && [ ! -L "$p" ] && [ ! -e "$STAGE/of16/system/lib64/$lib" ]; then
        cp -a "$p" "$STAGE/of16/system/lib64/$lib"
        N_LIBS=$((N_LIBS + 1))
    fi
done < <(grep '^  ' "$WORK/closure.txt")
echo "Staged $N_LIBS shared libraries into /of16/system/lib64"
find "$STAGE/of16/system/bin" -type f -exec chmod 755 {} +
find "$STAGE/of16/system/lib64" -type f -exec chmod 755 {} +

echo "=== [3/7] replace PID1 chain with Skyward Android 12 userspace ==="
for f in "$OF16_ROOT"/*.rc "$OF16_ROOT"/*_contexts "$OF16_ROOT"/*_contexts.bin \
         "$OF16_ROOT"/sepolicy "$OF16_ROOT"/prop.default "$OF16_ROOT"/default.prop; do
    [ -e "$f" ] && rm -f "$f"
done
for f in "$SKY_ROOT"/*.rc "$SKY_ROOT"/*_contexts "$SKY_ROOT"/*_contexts.bin \
         "$SKY_ROOT"/sepolicy "$SKY_ROOT"/prop.default "$SKY_ROOT"/default.prop; do
    [ -e "$f" ] && cp -a "$f" "$OF16_ROOT/"
done
[ -e "$SKY_ROOT/plat_file_contexts" ] && cp -a "$SKY_ROOT/plat_file_contexts" "$OF16_ROOT/file_contexts"

rm -rf "$OF16_ROOT/system/bin" "$OF16_ROOT/system/lib64" \
       "$OF16_ROOT/system/etc/selinux" "$OF16_ROOT/linkerconfig"
cp -a "$SKY_ROOT/system/bin" "$OF16_ROOT/system/bin"
cp -a "$SKY_ROOT/system/lib64" "$OF16_ROOT/system/lib64"
cp -a "$SKY_ROOT/system/etc/selinux" "$OF16_ROOT/system/etc/selinux"
cp -a "$SKY_ROOT/system/etc/init/hw/init.rc" "$OF16_ROOT/system/etc/init/hw/init.rc"
cp -a "$SKY_ROOT/linkerconfig" "$OF16_ROOT/linkerconfig"
ln -sfn /system/bin/init "$OF16_ROOT/init"
chmod 755 "$OF16_ROOT/system/bin/init" "$OF16_ROOT/system/bin/linker64"

echo "=== [4/7] install OF16 view, hybrid tools and config ==="
mkdir -p "$OF16_ROOT/of16"
cp -a "$STAGE/of16/." "$OF16_ROOT/of16/"
cp -a "$SCRIPT_DIR/skyward-recovery" "$OF16_ROOT/system/bin/skyward-recovery"
cp -a "$SCRIPT_DIR/nsprop" "$OF16_ROOT/system/bin/nsprop"
cp -a "$SCRIPT_DIR/of16_boot.sh" "$OF16_ROOT/system/bin/of16_boot.sh"
mkdir -p "$OF16_ROOT/skyward"
cp -a "$SCRIPT_DIR/device.toml" "$OF16_ROOT/skyward/device.toml"
chmod 644 "$OF16_ROOT/skyward/device.toml"
chmod 755 "$OF16_ROOT/system/bin/skyward-recovery" "$OF16_ROOT/system/bin/nsprop" \
          "$OF16_ROOT/system/bin/of16_boot.sh"
# PBRP16 stores /sbin/* as 0644 in the cpio archive and relies on a runtime
# "chmod 0755 /sbin/*" to make foxstart.sh executable. Set the mode in the
# image as well so /sbin/foxstart.sh never exits with error 126.
find "$OF16_ROOT/sbin" -maxdepth 1 -type f -exec chmod 755 {} +
rm -rf "$OF16_ROOT/skyward_env.tgz" "$OF16_ROOT/a14ks" "$OF16_ROOT/system/bin/payload"

echo "=== [5/7] patch init.rc (service recovery + udon USB configfs) ==="
python3 "$SCRIPT_DIR/patch_init_rc.py" \
    "$OF16_ROOT/system/etc/init/hw/init.rc" "$SCRIPT_DIR/init.recovery.usb.rc"

echo "=== [6/7] repack ramdisk (PBRP16 boot header / kernel preserved) ==="
python3 "$SCRIPT_DIR/pack_aosp_ramdisk.py" \
    "$OF16_IMG" "$OF16_ROOT" "$WORK/raw.img" --sync_root > "$WORK/pack.log"
tail -5 "$WORK/pack.log"

echo "=== [7/7] add AVB hash footer ==="
"$AVBTOOL" add_hash_footer \
    --image "$WORK/raw.img" \
    --partition_size "$PARTITION_SIZE" --partition_name recovery \
    --algorithm NONE --salt "$SALT" \
    --rollback_index 1 --rollback_index_location 0 \
    --append_to_release_string "$TAG"
cp "$WORK/raw.img" "$OUT"
echo "OUTPUT: $OUT"
md5sum "$OUT"
