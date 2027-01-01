#!/system/bin/sh
echo 0 > /sys/fs/selinux/enforce
# Clear Android BCB on recovery entry: neither recovery.fstab nor DT fstab
# lists /misc in this hybrid, so TWRP's clear_bootloader_message() cannot
# find it. Without this, "adb shell reboot" from OF16 loops back to recovery.
dd if=/dev/zero of=/dev/block/bootdevice/by-name/misc bs=1088 count=1 conv=notrunc 2>/dev/null
echo "OF16_BOOT: cleared BCB rc=$?" > /dev/kmsg
echo "OF16_BOOT: start skyward services" > /dev/kmsg
/system/bin/skyward-recovery services >/dev/kmsg 2>&1 &
sleep 1
i=0
while [ $i -lt 45 ]; do
  /system/bin/skyward-recovery data >/dev/kmsg 2>&1 && break
  sleep 1
  i=$((i+1))
done
echo "OF16_BOOT: data rc=$i" > /dev/kmsg

# OF16 init.recovery.qcom.rc on boot:
#   1) mount /firmware from modem${ro.boot.slot_suffix} and start remoteproc1
#      (ADSP); PMIC fuel-gauge only registers /sys/class/power_supply/battery
#      after ADSP is up, otherwise TWRP shows a bogus battery level.
#   2) chmod /dev/awinic_haptic; haptics are driven directly via the kernel
#      FF device in libminuitwrp.so (no AIDL vibrator HAL in this hybrid).
SLOT=$(getprop ro.boot.slot_suffix)
mkdir -p /firmware
mount -t vfat -o ro "/dev/block/bootdevice/by-name/modem$SLOT" /firmware
echo "OF16_BOOT: firmware rc=$? slot=$SLOT" > /dev/kmsg
RPROC=$(cat /sys/class/remoteproc/remoteproc1/state 2>/dev/null)
if [ "$RPROC" != "running" ]; then
  echo start > /sys/class/remoteproc/remoteproc1/state
fi
k=0
while [ ! -e /sys/class/power_supply/battery/capacity ] && [ "$k" -lt 50 ]; do
  sleep 0.2
  k=$((k+1))
done
echo "OF16_BOOT: battery wait=$k state=$(cat /sys/class/remoteproc/remoteproc1/state 2>/dev/null)" > /dev/kmsg
umount /firmware
[ -e /dev/awinic_haptic ] && chmod 0666 /dev/awinic_haptic
echo "OF16_BOOT: awinic haptic ready" > /dev/kmsg

# OF16 TWRP startup does two things that kill ADB in this hybrid:
#   twrp.cpp:246  property_set("ctl.stop", "adbd")   (OF_ADVANCED_SECURITY)
#   partitionmanager.cpp:3134/3141  sys.usb.config = none -> "mtp,adb"
# v9 init.rc now has a proper configfs trigger for "mtp,adb", so both MTP
# and ADB work together. The watchdog only rescues unsupported config values
# (e.g. a stuck "none" or "mass_storage,adb") and restarts Skyward's adbd
# after TWRP's ctl.stop.
(
  j=0
  while [ "$j" -lt 25 ]; do
    sleep 2
    cfg=$(getprop sys.usb.config)
    if [ "$cfg" != "adb" ] && [ "$cfg" != "mtp,adb" ] && [ "$cfg" != "fastboot" ] && [ "$cfg" != "sideload" ]; then
      setprop sys.usb.config none
      sleep 1
      setprop sys.usb.config adb
    fi
    setprop ctl.start adbd
    setprop orangefox.adb.status 1
    pidof adbd >/dev/null 2>&1 && break
    j=$((j+1))
  done
  echo "OF16_BOOT: adb watchdog done cfg=$(getprop sys.usb.config)" > /dev/kmsg
) &
/system/bin/nsprop rprivate /
echo "OF16_BOOT: enter child ns" > /dev/kmsg
exec /system/bin/unshare -f -m /system/bin/sh -c '
  /system/bin/nsprop bind /of16/system /system
  echo "OF16_BOOT: bind system rc=$?" > /dev/kmsg
  /system/bin/nsprop bind /of16/system/etc /etc
  echo "OF16_BOOT: bind etc rc=$?" > /dev/kmsg
  export LD_LIBRARY_PATH=/system/lib64
  export PATH=/system/bin:/sbin
  exec /system/bin/recovery >/dev/kmsg 2>&1
'
