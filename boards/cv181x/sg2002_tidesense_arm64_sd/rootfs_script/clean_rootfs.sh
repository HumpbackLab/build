#!/bin/bash

SYSTEM_DIR=$1
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
install -m 0755 "$SCRIPT_DIR/S21imu_priority" "$SYSTEM_DIR/etc/init.d/S21imu_priority"
rm -rf $SYSTEM_DIR/mnt/system/usr
rm -rf $SYSTEM_DIR/mnt/system/lib
rm -rf $SYSTEM_DIR/mnt/system/lib/libsns_gc*
rm -rf $SYSTEM_DIR/mnt/system/lib/libsns_imx*
rm -rf $SYSTEM_DIR/mnt/system/lib/libsns_sc*
rm -rf $SYSTEM_DIR/mnt/system/lib/libcipher.so

rm -rf $SYSTEM_DIR/mnt/system/m2m-deinterlace.ko
rm -rf $SYSTEM_DIR/mnt/system/efivarfs.ko

du -sh $SYSTEM_DIR/* |sort -rh

rm -rf $SYSTEM_DIR/etc/init.d/S23ntp
rm -rf $SYSTEM_DIR/bin/ntpd

install -m 0755 "$SCRIPT_DIR/S77rndis" "$SYSTEM_DIR/etc/init.d/S77rndis" || exit 1

# Match Windows' inbox RNDIS6 driver in both RNDIS-only and UVC+RNDIS modes.
USB_SCRIPT="$SYSTEM_DIR/etc/run_usb.sh"
if ! grep -q '5162001.*sub_compatible_id' "$USB_SCRIPT"; then
	sed -i '/echo RNDIS .*\/compatible_id/a\    echo 5162001 >$CVI_FUNC/rndis.usb$FUNC_NUM/os_desc/interface.rndis/sub_compatible_id' "$USB_SCRIPT"
fi

# Also support existing boot images whose reference DT still assigns FSIN/I2C
# to a nonexistent display panel. Do not let mipi_tx claim those GPIOs.
KO_LOADER="$SYSTEM_DIR/mnt/system/ko/loadsystemko.sh"
if [ -f "$KO_LOADER" ]; then
	sed -i 's@^insmod /mnt/system/ko/cv181x_mipi_tx.ko.*@insmod /mnt/system/ko/cv181x_mipi_tx.ko gpio=-1,0,-1,0,-1,0@' "$KO_LOADER"
fi
