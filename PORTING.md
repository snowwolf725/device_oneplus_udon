# OnePlus udon / CPH2487：OrangeFox 16 的 `/data` 解密与 GUI 启动方案

本文档记录 OnePlus 11R / Ace 2（`udon`，国际版 `CPH2487`）在 Android 16 OTA 之后，如何让 OrangeFox 16（OF16 / TWRP）解密并访问 `/data` 的完整方案、推导过程与取舍理由。

最终方案不是「让 OF16 自己解密」，而是 **用 Skyward 的 PID1 init 启动链完成 `/data` 解密，再在子 mount namespace 中启动 OF16 的 TWRP GUI**。交付镜像为 `OrangeFox-R12.0-sky-pid1-gui-v16.img`（AVB release string `sky-pid1-gui-v16`，MD5 `7209be8d4b41a65087e4466d3d3a8506`），已刷入 `recovery_a` / `recovery_b` 并完成在线验证。

---

## 1. 背景：Android 16 之后的 `/data` 加密栈

设备当前系统的用户数据分区为 FBE v2 + 元数据加密：

* `userdata` 文件系统为 `f2fs`，启用 `inlinecrypt`；
* metadata 加密方式为 `aes-256-xts:wrappedkey_v0`；
* 解密链依赖 QSEE / RPMB / KeyMint / Keystore2 / Gatekeeper / vold metadata key，最终通过 `dm-inlinecrypt` 建立 `/dev/block/dm-*`，再挂载到 `/data`。

任何 recovery 要读写 `/data/media/0`（内部存储、MTP、备份、OTA），都必须完整走通这条依赖硬件可信执行环境的密钥链，而不能直接挂载原始块设备 `/dev/block/sda14`。

---

## 2. 为什么不能让 OF16 自身解密 `/data`

### 2.1 现象

在 OF16 PID1 下直接启动 TWRP，或通过 mount namespace 在 OF16 PID1 下模拟 Skyward 的 12 个前置 HAL / 守护进程，解密都会在 QSEE / KeyMint 阶段失败：

```text
-33  = INVALID_KEY_BLOB            (QSEE / KeyMint 拒绝 key blob)
-8   = INCOMPATIBLE_BLOCK_MODE     (dm-inlinecrypt 参数不匹配)
I:Unable to mount '/data'
```

### 2.2 根因定位过程

| 实验 | 结论 |
| --- | --- |
| hook `property_get` / `__system_property_get` / `QSEECom_send_cmd` 对比 HAL→TA 请求 | 请求字节逐字节一致，**排除 TA 与 HAL 参数差异** |
| 同一次启动内做 A / B / A′ 对照、1 字节镜像实验 | 失败与镜像内容无关，随启动环境变化 |
| 在 OF16 PID1 下用 `unshare -f -m` + `nsprop` 复刻 Skyward 12 前置服务与 9 步密钥链（`output/of16_ns_bringup.sh` / `of16_ns_child.sh`） | 仍返回 `-33`，说明仅补齐服务和挂载不够 |
| 把 OF16 的 PID1 init 链完整替换为 Skyward 原生链（`output/build_sky_pid1.sh`） | **`/data` 稳定解密成功**，出现 `/dev/block/dm-17` f2fs inlinecrypt |

结论：`-33` 的根因在 **OF16 自身的 PID1 init / Android 16 userspace 早期状态**（property area、SELinux 策略、VNDK APEX 挂载、init.rc 触发顺序、设备节点属主与 HAL 启动时机），而不是 TZ/TA 或 HAL 的请求内容。只要 PID1 链来自 Skyward（与厂商 vendor/TZ 同代），解密就成立；反之，把 OF16 的 init 塞进 Skyward 也会破坏解密。

### 2.3 澄清：`skyward-system-init` 不是解密用的 init

`skyward/crates/skyward-system-init` 编译为 `skyward/system-init`，是 Skyward 的 **系统启动 first-stage pre-init**，不是 recovery 的 PID1 init；它不包含 `skyward-crypto`、FBE、KeyMint、metadata/vold 解密逻辑，因此对 recovery 解密 `/data` 没有直接帮助。真正承担解密的是 Skyward recovery 的 `skyward-recovery` 二进制（内部的 `prepare()` / `bring_up()` / `Cmd::Services` / `Cmd::Data` 与 `skyward-crypto` 9 步密钥链）。

---

## 3. 采用方案：Skyward PID1 解密 + 子 ns 中的 OF16 TWRP GUI

### 3.1 分层架构

```text
GKI 6.6 kernel + OF16 boot header v4 (LZ4 legacy ramdisk, 100 MB recovery, AVB footer)
└── PID1 = /system/bin/init  (Skyward Android 12 原生 init、rc、SELinux、property)
    └── service recovery /system/bin/of16_boot.sh
        │  [父 mount namespace：保持 Skyward 解密环境]
        ├── 直清 misc BCB (1088 B)
        ├── skyward-recovery services &   → 12 前置 HAL/服务 + 9 步密钥链
        ├── skyward-recovery data         → /dev/block/dm-17 → /data (f2fs inlinecrypt)
        ├── 挂载 modem$firmware → 启动 remoteproc1 (ADSP) → battery 节点就绪
        ├── adbd watchdog (OF_ADVANCED_SECURITY 的 ctl.stop 兜底)
        └── unshare -f -m  [子 mount namespace]
            ├── nsprop rprivate /
            ├── nsprop bind /of16/system /system   (OF16 linker64 + recovery + 107 库)
            ├── nsprop bind /of16/system/etc /etc  (recovery.fstab / fox.cfg)
            └── exec /system/bin/recovery          (OF16 TWRP GUI + ADB + MTP)
```

### 3.2 为什么这样设计

1. **必须换 PID1**：如 §2 所证，解密链只有在 Skyward Android 12 PID1 环境下才能通过 QSEE/KeyMint 校验；保留 OF16 boot header / kernel / 附加资源，只替换 PID1 用户态，可把风险限制在最小范围。
2. **不能直接跑 OF16 recovery**：OF16 的 `/system/bin/linker64`、`/system/lib64`、`.rc`、`/etc/recovery.fstab` 与 Skyward 的 Android 12 基库不兼容，早期出现 linker64 pthread `SIGSEGV`、VNDK APEX loop fd 被 SELinux 拒绝、以及 `Unable to open fstab at '/etc/recovery.fstab'`（`exit 255`）。
3. **用 mount namespace 做视图隔离，而不是合并两套 userland**：父 ns 保留 Skyward 已解密挂载的 `/data`（`/dev/block/dm-17`）、设备节点与 HAL；子 ns 只绑定 OF16 的 `/system` 与 `/etc` 视图，设置 `LD_LIBRARY_PATH=/system/lib64`、`PATH=/system/bin:/sbin` 后 exec OF16 `recovery`。两套 userland 各取所需、互不覆盖。
4. **保留 OF16 GUI 体验**：DRM 显示、触控、TWRP 菜单、ADB、MTP、电量与震动反馈全部来自 OF16 代码；只需针对混合环境修补少数与 PID1 状态耦合的假设。

---

## 4. 启动与解密流程细节

### 4.1 ramdisk 组成

* 基础：`/tmp/of16_ns_unpack`（OF16 boot header、kernel、cmdline、附加资源）；
* PID1 替换（`build_sky_pid1.sh`）：移除 OF16 顶层 `*.rc` / `*_contexts` / `sepolicy` / `prop.default`，复制 Skyward 的 `*.rc` / `*_contexts` / `sepolicy` / `prop.default` / `file_contexts`；整体替换 `/system/bin`、`/system/lib64`、`/system/etc/selinux`、`/system/etc/init/hw/init.rc`、`/linkerconfig`；`/init -> /system/bin/init`；
* OF16 附加视图：`/of16/system/bin/{recovery,linker64,minadbd,fsck.f2fs,e2fsck,make_f2fs,mke2fs,toybox,sh,logcat,resetprop}` + toybox applet 软链 + `/tmp/of16_userspace/lib64/*.so`（共 107 个依赖库）+ `minadbd` 的 `NEEDED` 库 + `/of16/system/etc`；
* 混合工具：`/system/bin/skyward-recovery`（patched）、`/system/bin/nsprop`、`/system/bin/unshare`、`/system/bin/of16_boot.sh`；
* 打包：`pack_aosp_ramdisk.py` 按原 cpio 条目重建并 `--sync_root`，随后 `avbtool add_hash_footer`：

```bash
avbtool add_hash_footer \
  --image /tmp/sky_pid1_gui_v16_raw.img \
  --partition_size 104857600 --partition_name recovery \
  --algorithm NONE --salt 15f12b9cb081949c8e5e3ba987078e4a4aad76a67d9e4c6143bd593350741618 \
  --rollback_index 1 --rollback_index_location 0 \
  --append_to_release_string sky-pid1-gui-v16
```

### 4.2 `of16_boot.sh` 的执行顺序

1. `echo 0 > /sys/fs/selinux/enforce`：VNDK APEX loop fd 需要 permissive（否则 `avc denied { use } ... tclass=fd`）。
2. **清 BCB**：`dd if=/dev/zero of=/dev/block/bootdevice/by-name/misc bs=1088 count=1 conv=notrunc`。混合 ramdisk 的 `/etc/recovery.fstab` 与 DT fstab 都没有 `/misc` 条目，`clear_bootloader_message()` 会报 `failed to find /misc partition`，若不清零，`adb shell reboot` 会一直回到 recovery。
3. **启动 Skyward 前置服务**：`/system/bin/skyward-recovery services &`（patched `Cmd::Services` 会先调用原生 `prepare()` 挂载 super 逻辑分区并 `bring_up()`）。
4. **执行解密**：循环调用 `/system/bin/skyward-recovery data` 最多 45 次直至成功，建立 `/dev/block/dm-17` 并挂载 `/data`。
5. **电量硬件 bring-up**：挂载 `/dev/block/bootdevice/by-name/modem$SLOT` 到 `/firmware`，`echo start > /sys/class/remoteproc/remoteproc1/state` 启动 ADSP；PMIC fuel-gauge 只有在 ADSP 起来后才注册 `/sys/class/power_supply/battery`，否则电量显示异常。等待节点出现后卸载 `/firmware`。
6. `chmod 0666 /dev/awinic_haptic`，并启动 ADB watchdog（每 2 秒检查 `sys.usb.config`，异常值归一化为 `adb`，重新 `ctl.start adbd` 与 `orangefox.adb.status=1`）。
7. `nsprop rprivate /` 后 `unshare -f -m`，子 ns 内绑定 `/of16/system` → `/system`、`/of16/system/etc` → `/etc`，exec `/system/bin/recovery`。

### 4.3 USB / MTP / ADB 配置

Skyward 的 `init.rc` USB 段被 `device/oneplus/udon/recovery/root/init.recovery.usb.rc` 完整替换，恢复 udon 原生 configfs gadget：`idVendor 0x22d9` / `idProduct 0x2765`、`configuration "mtp_adb"`、`ffs.mtp`（`no_disconnect=1`）、`ffs.adb`、`sys.usb.mtp.device_type 3`、`sys.usb.mtp.batchcancel 1`，并写入 `bcdUSB 0x0200` 与 `os_desc/use 0`（Windows 枚举 MTP+ADB 的实测可用组合）。

---

## 5. 关键源码改动清单

### 5.1 OrangeFox 源码（`bootable/recovery/`）

| 文件 | 改动 | 目的 |
| --- | --- | --- |
| `partition.cpp` `TWPartition::Is_Mounted()` | 优先读 `/proc/mounts` 判断挂载点 | 信任 Skyward 已建立的 `/data` 挂载，而非 TWRP 自己的状态表 |
| `partition.cpp` `TWPartition::Mount()` | `/data` 且 `/data/media/0` 存在时直接 `return true` | 阻止重新挂载原始加密设备 `/dev/block/sda14` |
| `partition.cpp` `TWPartition::UnMount()` | 若 `/proc/mounts` 显示 `/data` 来自 `/dev/block/dm-` 且 `/data/media/0` 存在，直接 `return true` | `Setup_Data_Media()` 探测后会调用 `UnMount(true)`，保护解密挂载不被卸载；这是 MTP 空白的真正根因 |
| `partitionmanager.cpp` `Add_Remove_MTP_Storage()` | `MTP_MESSAGE_ADD_STORAGE` 条件放宽到 `Storage_Path` 为 `/data/media` 或 `/data/media/0` 且 `/data/media/0` 存在 | 让 MTP server 收到 `sending message to add ... '/data/media/0' '內部儲存'` |
| `twrp-functions.cpp` `TWFunc::Clear_Bootloader_Message()` | `clear_bootloader_message()` 失败时直写 `/dev/block/bootdevice/by-name/misc` 前 1088 字节清零 | 修复 `adb shell reboot` 循环回 recovery |
| `minuitwrp/events.cpp` `vibrate()` | detached 线程遍历 `/dev/input/event*`，直接尝试 `EVIOCSFF(FF_CONSTANT, level=0x6000)`，成功即 `EV_FF` on → 延时 → off → `EVIOCRMFF` | 绕开在混合用户态下 `SIGABRT` 的 AAC Richtap / AIDL vibrator HAL；不阻塞触控线程 |
| `gui/gui.cpp` | `input_timeout_ms = 0` | 修复触控点击延迟 1–5 秒 |
| `minuitwrp/graphics_drm.cpp` | `drm_blank()` 增 `pipeline_enabled`，`update_plane_fb()` 仅更新 `FB_ID` 并 5×20ms 重试 | DRM 显示与刷新稳定性 |

震动补充说明：`qcom-hv-haptics`（recovery 中为 `/dev/input/event4`）的 `EVIOCGBIT(EV_FF)` 宣称支持 `FF_RUMBLE` / `FF_PERIODIC` / `FF_CONSTANT`，但实测 `EVIOCSFF` 只有 **`FF_CONSTANT`** 成功，其余返回 `-EINVAL`；在 TWRP 进程内 `EVIOCGBIT` 筛选结果亦不可靠，故改为「直接上传效果探测」而不用能力位判断。

### 5.2 Skyward 侧

* `skyward-recovery` 的 `Cmd::Services` 打补丁调用原生 `prepare(&cfg, slot)`（上游 `Cmd::Services` 不调用 `prepare()`，导致 `/vendor/etc/fstab.qcom` 未挂载、`data` 报 `the phone's own table says nothing about /data`）；编译产物置于 `system/bin/skyward-recovery`。
* `skyward_device_of16_ns.toml` 保留 udon 原生 12 前置服务、模块加载顺序、`permissive = true`、`mtp = true`。

### 5.3 打包脚本修复

`output/unpack_aosp_ramdisk.py` / `pack_aosp_ramdisk.py`：解包时用 `os.chmod(target, mode & 0o7777)` 恢复 cpio mode，打包时 root 权限优先，避免 `/system/bin/init`、`fsck.f2fs` 等 55 个可执行文件失去执行位导致 PID1 无法启动。

### 5.4 设备树

`device/oneplus/udon/recovery/root/init.recovery.usb.rc` 作为混合 ramdisk USB configfs 段的唯一来源；其余设备树配置（`BoardConfig.mk` 中 boot header v4、100 MB recovery、AVB、`RECOVERY_SDCARD_ON_DATA := true`）保持不变。

---

## 6. 编译与刷入

正确的 lunch 组合是 **`fox_udon-bp2a-eng`**（见 `build_udon.sh`）。必须使用 `mka`，直接 `ninja -f out/soong/build.fox_udon.ninja` 会因 `unknown pool name 'highmem_pool'` 失败。

```bash
cd /home/snowwolf725/orangefox_16
source build/envsetup.sh
lunch fox_udon-bp2a-eng
mka recovery          # 重编 recovery 及 partition / partitionmanager / twrp-functions 补丁
mka libminuitwrp      # 重编 libminuitwrp.so（FF_CONSTANT 震动）

# 直接把编译出的 OF16 image 与 Skyward image 转换为可解密的混合 image
./device/oneplus/udon/script/build.sh <OF_16的image> <skyward的 image>
# 默认输出到 <OF16_dir>/<OF16_stem>-hybrid.img，可用 -o 指定路径

fastboot flash recovery_a <OF16_stem>-hybrid.img
fastboot flash recovery_b OrangeFox-R12.0-sky-pid1-gui-v16.img
fastboot reboot recovery
```

---

## 7. 验证清单

启动后从 `/tmp/recovery.log` 与 `/dev/kmsg` 确认以下关键点：

```text
# BCB 已清
I:Cleared BCB directly on /dev/block/bootdevice/by-name/misc
OF16_BOOT: cleared BCB rc=0

# 解密成功（父 ns 与 TWRP 子 ns 一致）
/dev/block/dm-17 on /data type f2fs (rw, ..., inlinecrypt)
I:sending message to add 65537 '/data/media/0' '內部儲存'
I:Message sent, add storage ID: 65537 '/data/media/0'
# 不应出现 Unable to mount '/data' 或 Can't probe device /dev/block/sda14

# 硬件与交互
/sys/class/remoteproc/remoteproc1/state = running
/sys/class/power_supply/battery/capacity 正常
I:Haptics: /dev/input/event4 FF_CONSTANT id=0 ms=300
sys.usb.config = mtp,adb ; adbd 存活 ; Windows WPD 显示 OnePlus 11R 5G
```

先前必须避免的失败模式：

* `the phone's own table says nothing about /data` → 缺少 `prepare()`；
* `Critical Error: Unable to open fstab at '/etc/recovery.fstab'` → 子 ns 未绑定 OF16 `/etc`；
* `failed to find /misc partition` → 需在 `of16_boot.sh` 与 `twrp-functions.cpp` 直清 BCB；
* `Unable to mount '/data'` / MTP 空白 → `Setup_Data_Media()` 卸载了 dm-17 挂载；
* `Haptics: no FF_CONSTANT input device found` / 触控延迟 → 使用 `FF_RUMBLE` 或同步等待 AIDL HAL；
* `AVC denied { use } tclass=fd` → VNDK APEX 需 permissive。

---

## 8. 取舍与已知限制

* **两套用户态共存而非统一**：Skyward PID1 负责解密，OF16 负责 UI/工具；因此 `of16_boot.sh` 中的 watchdog、permissive、BCB 直清都是混合环境必需的兜底，不是上游 TWRP 通用行为。
* **震动不经过 Android vibrator HAL**：由 `libminuitwrp.so` 直接驱动内核 FF 设备，保证触控反馈即时且不阻塞；代价是强度/波形不可通过系统设置调节。
* **电量依赖 ADSP**：必须先挂载 `modem$SLOT` 固件并启动 `remoteproc1`，否则 fuel-gauge 节点不存在。
* **转换脚本自包含**：`device/oneplus/udon/script/` 内含 `build.sh`、`unpack_aosp_ramdisk.py`、`pack_aosp_ramdisk.py`、`elf_closure.py`、`patch_init_rc.py`、`of16_boot.sh`、patched `skyward-recovery`、`nsprop`、混合专用 `device.toml` 与 `init.recovery.usb.rc`。只需两个输入镜像即可重建混合镜像，不依赖 `/tmp` 下手工准备的中间目录；`avbtool` 默认从 `$ANDROID_BUILD_TOP/out/host/linux-x86/bin/avbtool` 或 `/home/snowwolf725/orangefox_16/out/host/linux-x86/bin/avbtool` 查找，也可用 `AVBTOOL=` 覆盖。

---

## 9. 版本记录

| 版本 | 变更 |
| --- | --- |
| v1–v3 | 完整替换 PID1 为 Skyward 原生链，`/data` 解密成功（修复 cpio mode 执行位） |
| v4 | 引入子 ns 中 OF16 GUI；补 `prepare()`（v5）、OF16 `/etc`（v6） |
| v7–v9 | ADB watchdog、ADSP/电量、异步震动、configfs MTP+ADB |
| v10–v12 | 原生 `init.recovery.usb.rc`、震动改直驱 FF、TWRP `/proc/mounts` 判断 |
| v13–v14 | BCB 直清、`UnMount()` 保护 dm-17 解密挂载 |
| v15–v16 | `FF_CONSTANT` 探测式震动、`Add_Remove_MTP_Storage()` 路径放宽；v16 为当前稳定版 |
