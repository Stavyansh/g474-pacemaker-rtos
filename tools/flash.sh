#!/usr/bin/env bash
# Flash the built firmware to the NUCLEO-G474RE over its on-board ST-LINK/V3E.
# Usage: tools/flash.sh [Debug|Release]   (default: Debug)
set -euo pipefail
cfg="${1:-Debug}"
root="$(cd "$(dirname "$0")/.." && pwd)"
elf="$root/firmware/pacemaker/STM32CubeIDE/$cfg/pacemaker.elf"
cli="$(ls -d /opt/st/stm32cubeide_2.2.0/plugins/com.st.stm32cube.ide.mcu.externaltools.cubeprogrammer.linux64_*/tools/bin/STM32_Programmer_CLI | tail -1)"
[[ -f "$elf" ]] || { echo "No $elf - build first: tools/build.sh"; exit 1; }
exec "$cli" -c port=SWD mode=UR -w "$elf" -v -rst
