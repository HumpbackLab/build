#!/bin/sh
set -eu
# S99z_tidesense_startup loads the same startup.conf for manual and boot starts.
origin=$1
mode=$2
device_address=$3
host_address=$4
ROS_DOMAIN_ID=$5
TIDE_VIO_MAVLINK=$7
SCHUR_ROS=1
jpeg_quality=0
case "$mode" in
  off) SCHUR_ROS=0 ;;
  pose) ;;
  pose_images) jpeg_quality=$6 ;;
  *) echo "Invalid VIO output" >&2; exit 1 ;;
esac
export SCHUR_ROS ROS_DOMAIN_ID TIDE_VIO_MAVLINK
output=/mnt/data/tide-configurator/vio
camera_settings=/mnt/data/tide-configurator/camera.conf
poses=/dev/null
if [ "$origin" = manual ]; then poses=$output/poses.csv; fi
vio=/mnt/data/schurvins-gcc11-native-dds
if [ ! -x "$vio/run.sh" ] && [ "$origin" = boot ]; then
  vio=/mnt/data/schurvins-gcc11-static-micro-ros
  [ "$mode" = pose ] && [ -z "$TIDE_VIO_MAVLINK" ] || {
    echo "These VIO options require native DDS SchurVINS" >&2; exit 1
  }
  SCHUR_MICRO_ROS_AGENT=$host_address SCHUR_MICRO_ROS_DOMAIN=$ROS_DOMAIN_ID
  export SCHUR_MICRO_ROS_AGENT SCHUR_MICRO_ROS_DOMAIN
fi
run=$vio/run.sh
config=$vio/schurvins.yaml
PATH=/usr/sbin:/usr/bin:/sbin:/bin:$PATH; export PATH
binary=${run%/*}/bin/schurvins_stereo
pidfile=/run/tide-configurator-vio.pid
console_state=/run/tide-configurator-vio.console
restore_console() {
  [ -f "$console_state" ] || return 0
  read -r token previous <"$console_state" || true
  current=$(awk 'NR == 1 {print $1}' /proc/sys/kernel/printk)
  if [ "$current" = 3 ]; then printf '%s\n' "$previous" >/proc/sys/kernel/printk; fi
  rm -f "$console_state"
}
[ -x "$run" ] || { echo "SchurVINS is not installed: $run" >&2; exit 1; }
[ -f "$config" ] || { echo "VIO calibration is missing: $config" >&2; exit 1; }
case "$jpeg_quality" in
  ''|*[!0-9]*) echo 'Invalid JPEG quality' >&2; exit 1 ;;
esac
if [ "$jpeg_quality" -gt 99 ]; then
  echo 'JPEG quality must be 0..99' >&2
  exit 1
fi
if [ "$jpeg_quality" -eq 50 ]; then
  echo 'JPEG quality 50 is reserved by the encoder; use 49 or 51' >&2
  exit 1
fi
if [ -n "$TIDE_VIO_MAVLINK" ] || [ -f "$camera_settings" ] || [ "$jpeg_quality" -gt 0 ]; then
  help=$("$run" --help 2>&1 || true)
  if [ -n "$TIDE_VIO_MAVLINK" ] && ! echo "$help" | grep -q SCHUR_MAVLINK_CONFIG; then
    echo '当前 SchurVINS 不支持串口 MAVLink，请先部署新版安装包' >&2
    exit 1
  fi
  if [ -f "$camera_settings" ] && ! echo "$help" | grep -q TIDE_CAM_CONFIG_PATH; then
    echo 'SchurVINS is too old to read camera settings; deploy an updated package' >&2
    exit 1
  fi
  if [ "$jpeg_quality" -gt 0 ] && ! echo "$help" | grep -q SCHUR_JPEG_QUALITY; then
    echo 'SchurVINS is too old to publish stereo images; deploy an updated package' >&2
    exit 1
  fi
fi
for process in /proc/[0-9]*; do
  pid=${process##*/}
  [ -r "$process/cmdline" ] || continue
  command_line=$(tr '\000' ' ' <"$process/cmdline") || continue
  case "$command_line" in *"$binary --vio "*) echo "VIO is already running: $pid" >&2; exit 1 ;; esac
done
restore_console
mkdir -p "$output"
# Do not overwrite a standalone SchurVINS configuration.
SCHUR_MAVLINK_CONFIG=/run/tide-configurator-mavlink.yaml
export SCHUR_MAVLINK_CONFIG
printf '%s\n' "${TIDE_VIO_MAVLINK:-enabled: false}" > "$SCHUR_MAVLINK_CONFIG"
if [ "$SCHUR_ROS" = 1 ] && [ -z "${SCHUR_MICRO_ROS_AGENT:-}" ] && [ -z "${CYCLONEDDS_URI:-}" ]; then
  # Only discovery uses multicast. A different USB host can subscribe after boot.
  if [ -r /proc/net/igmp ]; then
    interface='name="usb0"'
    multicast=spdp
    # Fast DDS may advertise unrelated VPN and LAN addresses alongside USB.
    dont_route=true
    peers=
  else
    # Older TideSense kernels lack CONFIG_IP_MULTICAST.
    case "$device_address$host_address" in
      *[!0-9a-fA-F.:]*) echo 'Invalid DDS address' >&2; exit 1 ;;
    esac
    interface="address=\"$device_address\""
    multicast=false
    dont_route=false
    peers="<Peers><Peer Address=\"$host_address\"/></Peers>"
  fi
  cat >"$output/cyclonedds.xml" <<EOF
<CycloneDDS><Domain>
  <General>
    <Interfaces><NetworkInterface $interface/></Interfaces>
    <AllowMulticast>$multicast</AllowMulticast>
    <DontRoute>$dont_route</DontRoute>
    <MaxMessageSize>1400B</MaxMessageSize><FragmentSize>1200B</FragmentSize>
  </General>
  <Discovery><ParticipantIndex>auto</ParticipantIndex>$peers</Discovery>
</Domain></CycloneDDS>
EOF
  CYCLONEDDS_URI=file://$output/cyclonedds.xml; export CYCLONEDDS_URI
fi
# The board boots with all ISP warnings mirrored to a 115200 baud serial console.
# That synchronous output delays SC7U22 SPI reads beyond their 5 ms deadline.
# Keep messages in dmesg while VIO runs, then restore the console setting.
previous=$(awk 'NR == 1 {print $1}' /proc/sys/kernel/printk)
if [ "$previous" -gt 3 ]; then
  umask 077
  token=$$
  printf '%s %s\n' "$token" "$previous" >"$console_state"
  if ! printf '3\n' >/proc/sys/kernel/printk; then
    rm -f "$console_state"
    echo 'Cannot quiet the serial kernel console for VIO' >&2
    exit 1
  fi
fi
SCHUR_PREDICTION=0; export SCHUR_PREDICTION
unset SCHUR_JPEG_QUALITY
if [ "$jpeg_quality" -gt 0 ]; then
  SCHUR_JPEG_QUALITY=$jpeg_quality; export SCHUR_JPEG_QUALITY
fi
TIDE_CAM_CONFIG_PATH=$camera_settings; export TIDE_CAM_CONFIG_PATH
nohup setsid "$run" --vio "$config" auto "$poses" 0 >"$output/vio.log" 2>&1 </dev/null &
pid=$!
printf '%s\n' "$pid" >"$pidfile"
sleep 1
if [ ! -r "/proc/$pid/cmdline" ]; then
  rm -f "$pidfile"
  restore_console
  tail -n 15 "$output/vio.log" >&2 || true
  echo 'VIO exited during startup' >&2
  exit 1
fi
command_line=$(tr '\000' ' ' <"/proc/$pid/cmdline")
case "$command_line" in
  *"$binary --vio "*) printf 'running %s\n' "$pid" ;;
  *) rm -f "$pidfile"; restore_console; tail -n 15 "$output/vio.log" >&2 || true; echo 'VIO did not start' >&2; exit 1 ;;
esac
# Also restore the console if VIO exits while the browser is closed.
nohup setsid sh -c '
  pid=$1; binary=$2; state=$3; token=$4
  while [ -r "/proc/$pid/cmdline" ]; do
    command_line=$(tr "\000" " " <"/proc/$pid/cmdline")
    case "$command_line" in *"$binary --vio "*) sleep 1 ;; *) break ;; esac
  done
  if [ -f "$state" ]; then
    read -r active_token previous <"$state" || true
    [ "$active_token" = "$token" ] || exit 0
    current=$(awk "NR == 1 {print \$1}" /proc/sys/kernel/printk)
    if [ "$current" = 3 ]; then printf "%s\n" "$previous" >/proc/sys/kernel/printk; fi
    rm -f "$state"
  fi
' watch "$pid" "$binary" "$console_state" "${token:-}" >/dev/null 2>&1 </dev/null &
