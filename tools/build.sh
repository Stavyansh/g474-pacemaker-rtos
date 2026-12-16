#!/usr/bin/env bash
# Build the firmware. Usage: tools/build.sh [Debug|Release] [regen]
#   regen: let headless STM32CubeIDE regenerate the Makefiles (needed after
#          adding source files). Otherwise plain make on the generated Makefiles
#          (the headless IDE can hang on exit, so it runs under a timeout).
set -euo pipefail
cfg="${1:-Debug}"
root="$(cd "$(dirname "$0")/.." && pwd)"
dir="$root/firmware/pacemaker/STM32CubeIDE/$cfg"
if [[ "${2:-}" == regen || ! -f "$dir/makefile" ]]; then
  imp=(); [[ -d "$root/build-ws/.metadata/.plugins/org.eclipse.core.resources/.projects/pacemaker" ]] \
    || imp=(-import "$root/firmware/pacemaker/STM32CubeIDE")
  rm -f "$root/build-ws/.metadata/.lock"
  timeout -s KILL 120 /opt/st/stm32cubeide_2.2.0/stm32cubeide -nosplash \
    -application org.eclipse.cdt.managedbuilder.core.headlessbuild \
    -data "$root/build-ws" "${imp[@]}" -build "pacemaker/$cfg" || true
fi
export PATH="$(ls -d /opt/st/stm32cubeide_2.2.0/plugins/com.st.stm32cube.ide.mcu.externaltools.gnu-tools-for-stm32.*/tools/bin | tail -1):$PATH"
make -C "$dir" -j"$(nproc)" all
