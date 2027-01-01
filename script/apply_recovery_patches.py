#!/usr/bin/env python3
"""Idempotently apply the hybrid-recovery compatibility patches to PBRP 16.

These are the same fixes used in orangefox_16/bootable/recovery, adapted to
pbrp_16's source:
  * partition.cpp: trust /proc/mounts in Is_Mounted(); never mount the raw
    encrypted /dev/block/sda14 over Skyward's decrypted /data; never tear down
    the dm-inlinecrypt /data mount in UnMount().
  * partitionmanager.cpp: report /data/media/0 to MTP even when TWRP's own
    mount state disagrees.
  * twrp-functions.cpp: clear the 1088-byte Android BCB directly on /misc when
    recovery.fstab has no /misc entry.
  * minuitwrp/events.cpp: drive qcom-hv-haptics via EV_FF/FF_CONSTANT in a
    detached thread, bypassing the AIDL vibrator HAL that aborts in the hybrid.
  * minuitwrp/graphics_drm.cpp: establish the command-mode SDE pipeline once
    and update only FB_ID per flip, avoiding -EINVAL wait_for_idle on wakeup.
  * partition.cpp Setup_Data_Media(): mark TW_IS_DECRYPTED when Skyward PID1
    already decrypted /data so TWRP starts MTP automatically.
  * partitionmanager.cpp Process_Fstab() and data.cpp ReadSettingsFile():
    keep TW_IS_ENCRYPTED cleared once PID1 has decrypted /data, so TWRP does
    not print "I cannot load settings from encrypted device" or redirect
    settings to /data/recovery/Fox.

Run this before recompiling with /home/snowwolf725/pbrp_16/build.sh:
  python3 apply_recovery_patches.py
  cd /home/snowwolf725/pbrp_16 && ./build.sh
  cd device/oneplus/udon/script && ./build.sh <PBRP_16的image> <skyward的 image>
"""
import os
import sys

ROOT = os.environ.get("PBRP_RECOVERY_ROOT", "/home/snowwolf725/pbrp_16/bootable/recovery")


def replace_once(path, old, new, marker):
    full = os.path.join(ROOT, path)
    s = open(full, encoding="utf-8").read()
    if marker in s:
        print(f"SKIP  {path}: already patched")
        return
    if old not in s:
        raise RuntimeError(f"anchor not found in {path}:\n{old[:160]}")
    if s.count(old) != 1:
        raise RuntimeError(f"anchor is ambiguous in {path}: {s.count(old)} matches")
    s = s.replace(old, new, 1)
    open(full, "w", encoding="utf-8").write(s)
    print(f"PATCH {path}")


def patch_partition():
    replace_once(
        "partition.cpp",
        "#include <sstream>\n",
        "#include <sstream>\n#include <fstream>\n",
        "#include <fstream>\n",
    )
    replace_once(
        "partition.cpp",
        "bool TWPartition::Is_Mounted(void) {\n\tif (!Can_Be_Mounted)\n\t\treturn false;\n",
        """bool TWPartition::Is_Mounted(void) {
\tif (!Can_Be_Mounted)
\t\treturn false;

\t// In hybrid recovery the underlying PID1 may already have decrypted and
\t// mounted /data (dm-inlinecrypt) before TWRP starts. The st_dev check can
\t// miss that and then try to mount the raw encrypted block device, which
\t// fails and prevents Add_All_MTP_Storage from exporting internal storage
\t// over MTP. Trust /proc/mounts for the mount point as well.
\t{
\t\tstd::ifstream mounts("/proc/mounts");
\t\tstd::string line;
\t\twhile (std::getline(mounts, line)) {
\t\t\tsize_t p1 = line.find(' ');
\t\t\tif (p1 == std::string::npos) continue;
\t\t\tsize_t p2 = line.find(' ', p1 + 1);
\t\t\tif (p2 == std::string::npos) continue;
\t\t\tif (line.substr(p1 + 1, p2 - p1 - 1) == Mount_Point)
\t\t\t\treturn true;
\t\t}
\t}
""",
        "Trust /proc/mounts for the mount point as well.",
    )
    replace_once(
        "partition.cpp",
        "bool TWPartition::Mount(bool Display_Error) {\n\tint exfat_mounted = 0;\n",
        """bool TWPartition::Mount(bool Display_Error) {
\t// Hybrid recovery: Skyward PID1 already decrypted and mounted /data before
\t// TWRP starts. Never try to mount the raw encrypted block device over it.
\tif (Mount_Point == "/data" && access("/data/media/0", F_OK) == 0)
\t\treturn true;
\tint exfat_mounted = 0;
""",
        "Never try to mount the raw encrypted block device over it.",
    )
    replace_once(
        "partition.cpp",
        "bool TWPartition::UnMount(bool Display_Error, int flags) {\n\tif (Is_Mounted()) {\n",
        """bool TWPartition::UnMount(bool Display_Error, int flags) {
\tif (Is_Mounted()) {
\t\t// Hybrid recovery: Skyward PID1 already decrypted and mounted /data via
\t\t// dm-inlinecrypt. Setup_Data_Media() probes /data/media/0 and then calls
\t\t// UnMount(); tearing down this mount would leave MTP with no storage.
\t\tif (Mount_Point == "/data" && access("/data/media/0", F_OK) == 0) {
\t\t\tstd::ifstream mounts("/proc/mounts");
\t\t\tstd::string line;
\t\t\twhile (std::getline(mounts, line)) {
\t\t\t\tsize_t p1 = line.find(' ');
\t\t\t\tsize_t p2 = line.find(' ', p1 + 1);
\t\t\t\tif (p1 == std::string::npos || p2 == std::string::npos) continue;
\t\t\t\tif (line.substr(p1 + 1, p2 - p1 - 1) == Mount_Point &&
\t\t\t\t    line.substr(0, p1).find("/dev/block/dm-") == 0)
\t\t\t\t\treturn true;
\t\t\t}
\t\t}
""",
        "Setup_Data_Media() probes /data/media/0",
    )
    replace_once(
        "partition.cpp",
        '\t\t\tDataManager::SetValue(TW_INTERNAL_PATH, Mount_Point + "/media/0");\n\t\t\tUnMount(true);\n',
        '\t\t\tDataManager::SetValue(TW_INTERNAL_PATH, Mount_Point + "/media/0");\n'
        '\t\t\t// Hybrid recovery: Skyward PID1 already decrypted and mounted /data;\n'
        '\t\t\t// mark TWRP decryption state so MTP starts automatically instead of\n'
        '\t\t\t// waiting for a Decrypt_Data() pass that never runs here.\n'
        '\t\t\tDataManager::SetValue(TW_IS_DECRYPTED, 1);\n'
        '\t\t\tproperty_set("twrp.decrypt.done", "true");\n'
        '\t\t\tUnMount(true);\n',
        'property_set("twrp.decrypt.done", "true");',
    )


def patch_partitionmanager():
    replace_once(
        "partitionmanager.cpp",
        "\t\t} else if (message_type == MTP_MESSAGE_ADD_STORAGE && Part->Is_Mounted()) {\n",
        """\t\t} else if (message_type == MTP_MESSAGE_ADD_STORAGE &&
\t\t\t(Part->Is_Mounted() || ((Part->Storage_Path == "/data/media" || Part->Storage_Path == "/data/media/0") && access("/data/media/0", F_OK) == 0))) {
""",
        'Part->Storage_Path == "/data/media/0"',
    )
    replace_once(
        "partitionmanager.cpp",
        "\t#ifdef TW_INCLUDE_CRYPTO\n\t\tDataManager::SetValue(TW_IS_ENCRYPTED, 1);\n\t\tDecrypt_Data();\n\t#endif\n",
        """\t#ifdef TW_INCLUDE_CRYPTO
\t\t// Hybrid recovery: Skyward PID1 already decrypted and mounted /data
\t\t// (dm-inlinecrypt) before TWRP starts. Keep TW_IS_ENCRYPTED cleared so
\t\t// DataManager::ReadSettingsFile() does not misreport an encrypted
\t\t// device and redirect settings to /data/recovery/Fox.
\t\t{
\t\t\tTWPartition* dat = Find_Partition_By_Path("/data");
\t\t\tif (dat && (dat->Is_Decrypted || TWFunc::Path_Exists("/data/media/0"))) {
\t\t\t\tDataManager::SetValue(TW_IS_ENCRYPTED, 0);
\t\t\t\tDataManager::SetValue(TW_IS_DECRYPTED, 1);
\t\t\t\tproperty_set("twrp.decrypt.done", "true");
\t\t\t\tLOGINFO("Data already decrypted by PID1; skipping TWRP decryption state.\\n");
\t\t\t} else {
\t\t\t\tDataManager::SetValue(TW_IS_ENCRYPTED, 1);
\t\t\t\tDecrypt_Data();
\t\t\t}
\t\t}
\t#endif
""",
        "Data already decrypted by PID1; skipping TWRP decryption state.",
    )


def patch_data():
    replace_once(
        "data.cpp",
        """  int is_enc, has_data_media;

  GetValue(TW_IS_ENCRYPTED, is_enc);
  GetValue(TW_HAS_DATA_MEDIA, has_data_media);

  // if decryption fails, try to load/save some settings to /data/recovery/Fox/
  if (is_enc == 1 && has_data_media == 1 && (TWFunc::Path_Exists("/data/unencrypted/key/version") || GetIntValue(TW_IS_FBE) == 1)) {
""",
        """  int is_enc, is_dec, has_data_media;

  GetValue(TW_IS_ENCRYPTED, is_enc);
  GetValue(TW_IS_DECRYPTED, is_dec);
  GetValue(TW_HAS_DATA_MEDIA, has_data_media);

  // if decryption fails, try to load/save some settings to /data/recovery/Fox/
  if (is_enc == 1 && is_dec == 0 && has_data_media == 1 && (TWFunc::Path_Exists("/data/unencrypted/key/version") || GetIntValue(TW_IS_FBE) == 1)) {
""",
        "GetValue(TW_IS_DECRYPTED, is_dec);",
    )


def patch_twrp_functions():
    replace_once(
        "twrp-functions.cpp",
        """void TWFunc::Clear_Bootloader_Message() {
\tstd::string err;
\tif (!clear_bootloader_message(&err)) {
\t   LOGINFO("%s\\n", err.c_str());
\t}
}""",
        """void TWFunc::Clear_Bootloader_Message() {
\tstd::string err;
\tif (!clear_bootloader_message(&err)) {
\t   LOGINFO("%s\\n", err.c_str());
\t   // Hybrid recovery ramdisks may not have a /misc entry in either
\t   // recovery.fstab or the DT fstab, so clear the BCB directly.
\t   // sizeof(bootloader_message) = 32 (command) + 32 (status) + 1024 (recovery)
\t   const char* misc_dev = "/dev/block/bootdevice/by-name/misc";
\t   int fd = open(misc_dev, O_WRONLY | O_CLOEXEC);
\t   if (fd >= 0) {
\t       char zeros[1088] = {};
\t       ssize_t n = write(fd, zeros, sizeof(zeros));
\t       if (n == sizeof(zeros)) {
\t           fsync(fd);
\t           LOGINFO("Cleared BCB directly on %s\\n", misc_dev);
\t       } else {
\t           LOGINFO("Failed to clear BCB directly on %s: %s\\n", misc_dev, strerror(errno));
\t       }
\t       close(fd);
\t   } else {
\t       LOGINFO("Failed to open %s: %s\\n", misc_dev, strerror(errno));
\t   }
\t}
}""",
        "Cleared BCB directly on",
    )


def patch_events():
    ff_block = r'''int vibrate(int timeout_ms)
{
    if (timeout_ms > 10000) timeout_ms = 1000;

    // Hybrid recovery (Skyward PID1 + PBRP16 GUI) cannot run the AAC Richtap
    // AIDL vibrator HAL (its Android16 odm libraries abort under the mixed
    // userspace). Drive the kernel qcom-hv-haptics force-feedback input device
    // directly in a detached thread so touch input never blocks. Only
    // FF_CONSTANT is accepted by EVIOCSFF on this device (FF_RUMBLE and
    // FF_PERIODIC return -EINVAL), so probe by uploading the effect rather
    // than relying on EVIOCGBIT capability bits.
    std::thread([timeout_ms] {
        DIR* dir = opendir("/dev/input");
        if (!dir) {
            LOGI("Haptics: opendir(/dev/input) failed\n");
            return;
        }
        struct dirent* ent;
        while ((ent = readdir(dir)) != nullptr) {
            if (strncmp(ent->d_name, "event", 5) != 0) continue;
            char path[64];
            snprintf(path, sizeof(path), "/dev/input/%s", ent->d_name);
            int fd = open(path, O_RDWR | O_CLOEXEC);
            if (fd < 0) continue;
            struct ff_effect effect;
            memset(&effect, 0, sizeof(effect));
            effect.type = FF_CONSTANT;
            effect.id = -1;
            effect.replay.length = (uint16_t)timeout_ms;
            effect.u.constant.level = 0x6000;
            if (ioctl(fd, EVIOCSFF, &effect) < 0) {
                close(fd);
                continue;
            }
            struct input_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.type = EV_FF;
            ev.code = effect.id;
            ev.value = 1;
            if (write(fd, &ev, sizeof(ev)) == (ssize_t)sizeof(ev)) {
                LOGI("Haptics: %s FF_CONSTANT id=%d ms=%d\n", path, effect.id, timeout_ms);
                usleep(timeout_ms * 1000);
                ev.value = 0;
                if (write(fd, &ev, sizeof(ev)) == (ssize_t)sizeof(ev))
                    ioctl(fd, EVIOCRMFF, effect.id);
            }
            close(fd);
            closedir(dir);
            return;
        }
        closedir(dir);
        LOGI("Haptics: no input device accepted FF_CONSTANT\n");
    }).detach();
    return 0;
}
'''
    full = os.path.join(ROOT, "minuitwrp/events.cpp")
    s = open(full, encoding="utf-8").read()
    if "Haptics: no input device accepted FF_CONSTANT" in s:
        print("SKIP  minuitwrp/events.cpp: already patched")
        return
    start_marker = "#ifndef TW_NO_HAPTICS\n#ifndef TW_HAPTICS_TSPDRV\nint vibrate(int timeout_ms)\n"
    end_marker = "#endif\n#endif\n\n/* Returns empty tokens */"
    if start_marker not in s or end_marker not in s:
        raise RuntimeError("vibrate() block anchor not found in minuitwrp/events.cpp")
    i = s.index(start_marker)
    j = s.index(end_marker, i)
    guard = "#ifndef TW_NO_HAPTICS\n#ifndef TW_HAPTICS_TSPDRV\n"
    tail = "#endif\n#endif\n\n"
    s = s[:i] + guard + ff_block + tail + s[j + len(tail):]
    # Make <thread> unconditional for the hybrid haptics thread.
    s = s.replace("#ifdef USE_QTI_AIDL_HAPTICS_FIX_OFF\n#include <thread>\n#endif\n",
                  "#include <thread>\n", 1)
    open(full, "w", encoding="utf-8").write(s)
    print("PATCH minuitwrp/events.cpp")


def patch_drm():
    replace_once(
        "minuitwrp/graphics_drm.cpp",
        "static void drm_blank(minui_backend* backend __unused, bool blank) {\n",
        """static bool pipeline_enabled = false;

static void drm_blank(minui_backend* backend __unused, bool blank) {
  /* On the OnePlus udon command-mode SDE panel, tearing down and rebuilding
   * the CRTC pipeline with DRM_MODE_ATOMIC_ALLOW_MODESET on every blank/
   * unblank fails with -EINVAL ("failed wait_for_idle"), leaving the pipeline
   * unable to accept plane commits for 2-3 seconds after every wakeup. TWRP
   * already blanks the screen through the panel backlight brightness sysfs
   * node, so establish the pipeline once at init and leave it up afterwards.
   */
  if (blank || pipeline_enabled) {
    current_blank_state = blank;
    return;
  }

""",
        "if (blank || pipeline_enabled) {",
    )
    replace_once(
        "minuitwrp/graphics_drm.cpp",
        "  if (!ret) {\n    printf(\"Atomic Commit succeed\");\n    current_blank_state = blank;\n",
        "  if (!ret) {\n    printf(\"Atomic Commit succeed\");\n    current_blank_state = blank;\n    pipeline_enabled = true;\n",
        "pipeline_enabled = true;",
    )
    replace_once(
        "minuitwrp/graphics_drm.cpp",
        "static void update_plane_fb() {\n  uint32_t i, prop_id;\n",
        "static void update_plane_fb() {\n  uint32_t i;\n",
        "static void update_plane_fb() {\n  uint32_t i;\n",
    )
    replace_once(
        "minuitwrp/graphics_drm.cpp",
        r"""  /* Add conn-crtc association property required
   * for driver to recognize quadpipe topology.
   */
  add_prop(&conn_res, connector, Connector, main_monitor_connector->connector_id,
           "CRTC_ID", main_monitor_crtc->crtc_id);

  /* Add property */
  for(i = 0; i < number_of_lms; i++)
    drmModeAtomicAddProperty(atomic_req, plane_res[i].plane->plane_id,
                             fb_prop_id, drm_surfaces[current_buffer]->fb_id);

  /* Commit changes */
  int32_t ret;
  ret = drmModeAtomicCommit(drm_fd, atomic_req,
                 DRM_MODE_ATOMIC_ALLOW_MODESET, NULL);
""",
        r"""  /* The connector-CRTC association and quadpipe topology are established
   * once by setup_pipeline() during drm_init(). A per-flip commit that also
   * sets CRTC_ID needs DRM_MODE_ATOMIC_ALLOW_MODESET, which forces a full
   * kickoff on the Qualcomm SDE command-mode panel and may fail with -EINVAL
   * ("failed wait_for_idle") while the previous frame is still draining.
   * Update only the planes' FB_ID here.
   */
  for(i = 0; i < number_of_lms; i++)
    drmModeAtomicAddProperty(atomic_req, plane_res[i].plane->plane_id,
                             fb_prop_id, drm_surfaces[current_buffer]->fb_id);

  int32_t ret = 0;
  for (int attempt = 0; attempt < 5; ++attempt) {
    ret = drmModeAtomicCommit(drm_fd, atomic_req, 0, NULL);
    if (!ret)
      break;
    usleep(20000);
  }
""",
        "A per-flip commit that also",
    )


def main():
    if not os.path.isdir(ROOT):
        raise RuntimeError(f"PBRP recovery source not found: {ROOT}")
    patch_partition()
    patch_partitionmanager()
    patch_data()
    patch_twrp_functions()
    patch_events()
    patch_drm()
    print("Done. Now rebuild: cd /home/snowwolf725/pbrp_16 && ./build.sh")
    return 0


if __name__ == "__main__":
    sys.exit(main())
