#!/usr/bin/env bash
# Runs the .plg install script against a fake flash, /proc/cmdline and stubbed
# system commands. Never touches /boot, a kernel module or a GPU.
set -euo pipefail
project_dir=$(cd "$(dirname "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

python3 - "$project_dir/RTX-3090-Unlock.plg" "$work/install.sh" <<'PY'
import sys
from xml.etree import ElementTree
root = ElementTree.parse(sys.argv[1]).getroot()
script = next(f for f in root.findall("FILE") if f.get("Method") == "install").findtext("INLINE")
open(sys.argv[2], "w").write(script)
PY

# Point the script at the sandbox instead of the real system.
sed -i \
  -e "s#/boot/config/plugins/RTX-3090-Unlock#$work/flash#g" \
  -e "s#/proc/cmdline#$work/cmdline#g" \
  -e "s#/sys/module/nvidia#$work/sys-nvidia#g" \
  -e "s#/usr/local/emhttp/webGui/scripts/notify#$work/bin/notify#g" \
  "$work/install.sh"
grep -q '/boot/config/\|/proc/cmdline' "$work/install.sh" && { echo "install script still references host paths" >&2; exit 1; }

mkdir -p "$work/bin"
for command in modprobe logger notify python3 uname modinfo dmesg; do
  printf '#!/bin/bash\necho "%s $*" >> "%s/calls"\n' "$command" "$work" > "$work/bin/$command"
done
cat >> "$work/bin/uname" <<'SH'
echo 6.18.58-Unraid
SH
cat >> "$work/bin/modinfo" <<'SH'
echo "6.18.58-Unraid SMP preempt mod_unload"
SH
printf 'if [[ "${PYTHON_EXIT:-0}" != 0 ]]; then echo "specific boot validation error" >&2; fi\n' >> "$work/bin/python3"
printf 'exit "${PYTHON_EXIT:-0}"\n' >> "$work/bin/python3"
cat >> "$work/bin/dmesg" <<'SH'
if [[ "${UNLOCK_CONFIRMED:-0}" == 1 ]]; then
  echo '[ 12.3] pci 0000:0a:00.0: gpu_unlock: unlocked'
elif [[ "${UNLOCK_CONFIRMED:-0}" == 2 ]]; then
  echo '[ 12.3] pci 0000:0a:00.0: gpu_unlock: unlocked state could not be verified'
fi
SH
chmod +x "$work/bin/"*

run() {  # run CMDLINE [module present: 1/0] [managed installation: 1/0]
  rm -rf "$work/flash" "$work/calls"
  touch "$work/calls"
  printf '%s\n' "$1" > "$work/cmdline"
  mkdir -p "$work/flash/runtime"
  printf 'exit 0\n' > "$work/flash/runtime/prepare-firmware.sh"
  printf 'echo early-load >> "%s/calls"\n' "$work" > "$work/flash/runtime/early-load.sh"
  : > "$work/flash/runtime/configure-boot.py"
  if [[ "${3:-0}" == 1 ]]; then
    touch "$work/flash/enabled"
    echo '{}' > "$work/flash/boot-setup.json"
  fi
  if [[ "$2" == 1 ]]; then
    mkdir -p "$work/flash/payload/6.18.58-Unraid"
    echo ko > "$work/flash/payload/6.18.58-Unraid/gpu_unlock.ko"
  fi
  set +e
  PATH="$work/bin:$PATH" bash "$work/install.sh" 2>/dev/null
  status=$?
  set -e
}
configured='initrd=/bzroot modprobe.blacklist=nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm gpu_unlock.targets=all'

# Fresh install, no module for this kernel: refuse, do not touch NVIDIA.
run 'initrd=/bzroot' 0
[[ $status -ne 0 ]]
! grep -q '^modprobe' "$work/calls"

# Configured boot after a kernel change: keep the plugin, load NVIDIA, notify.
run "$configured" 0
[[ $status -eq 0 ]]
grep -qx 'modprobe nvidia' "$work/calls"
grep -q '^notify ' "$work/calls"
! grep -q early-load "$work/calls"

# Configured boot, boot options edited by hand: still run the loader.
PYTHON_EXIT=1 run "$configured" 1
[[ $status -eq 0 ]]
grep -q early-load "$work/calls"
grep -q '^notify ' "$work/calls"

# Fresh install, boot validation fails: refuse.
PYTHON_EXIT=1 run 'initrd=/bzroot' 1
[[ $status -ne 0 ]]
! grep -q early-load "$work/calls"
grep -q '^notify .*GPU Unlock setup failed.*-i warning' "$work/calls"
grep -q '^logger .*specific boot validation error' "$work/calls"
grep -q '^notify .*specific boot validation error' "$work/calls"

# Managed install with target removed: retain registration even if repair fails.
PYTHON_EXIT=1 run 'initrd=/bzroot' 1 1
[[ $status -eq 0 ]]
grep -q '^notify ' "$work/calls"
! grep -q early-load "$work/calls"
! grep -q '^modprobe' "$work/calls"

# Managed install with no matching module: retain registration.
run 'initrd=/bzroot' 0 1
[[ $status -eq 0 ]]
grep -q '^notify ' "$work/calls"
! grep -q '^modprobe' "$work/calls"

# Managed install with target removed and successful repair: pending, no loader.
run 'initrd=/bzroot' 1 1
[[ $status -eq 0 ]]
! grep -q early-load "$work/calls"
grep -q '^notify .*GPU Unlock pending restart.*-i normal' "$work/calls"
! grep -q '^notify .* -i warning' "$work/calls"

# Fresh successful install also reports pending restart, not failure.
run 'initrd=/bzroot' 1
[[ $status -eq 0 ]]
! grep -q early-load "$work/calls"
grep -q '^notify .*GPU Unlock pending restart.*-i normal' "$work/calls"

# Configured boot without positive kernel evidence cannot claim success.
run "$configured" 1
[[ $status -eq 0 ]]
grep -q early-load "$work/calls"
grep -q '^notify .*GPU Unlock activation not confirmed.*-i warning' "$work/calls"
! grep -q '^notify .*GPU Unlock confirmed at boot' "$work/calls"

# A partial match must not count as positive evidence.
UNLOCK_CONFIRMED=2 run "$configured" 1
[[ $status -eq 0 ]]
grep -q '^notify .*GPU Unlock activation not confirmed.*-i warning' "$work/calls"
! grep -q '^notify .*GPU Unlock confirmed at boot' "$work/calls"

# Positive evidence is explicitly limited to this boot.
UNLOCK_CONFIRMED=1 run "$configured" 1
[[ $status -eq 0 ]]
grep -q '^notify .*GPU Unlock confirmed at boot.*-i normal' "$work/calls"
! grep -q '^notify .* -i warning' "$work/calls"

echo 'Plugin install fail-safe checks passed (sandboxed).'
