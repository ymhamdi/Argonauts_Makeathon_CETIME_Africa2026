#!/usr/bin/env sh
# Build and run the firmware host tests on a PC (no board, no HAL, no ESP-IDF):
#   test_uart     firmware/common/uart_proto: CRC, the docs/uart.md example frames byte for byte,
#                 bad frames dropped and counted, resync
#   test_window   firmware/esp32/node/main/window.c: the 5 s window on fixed cases, Q_cold example
#   test_control  firmware/stm32/node/app/control.c: modes, interlocks, clipping, ack statuses
#   test_platform_logic  status_led.c (node 1 LEDs), relay_window.c (node 2 relay), node_app SAFE force_off
#   fuzz_setpoint the ESP32 setpoint JSON parser on 300 000 mutated keeper messages (rebuild it
#                 with -fsanitize=address,undefined to catch memory errors: see its header)
#   check_window  window.c against security/argosec/window.py on random windows (Python)
#   check_fake_stm32  firmware/tools/fake_stm32.py (bring-up STM32 stand-in): doc frames, gateway checks,
#                 the C window vs the simulator, setpoint loop (Python)
#   uart_vectors.h up to date with docs/uart.md (Python)
#
#   Linux / macOS / WSL:  sh firmware/tests/host/build.sh                 (CC=cc by default)
#   Windows (Git Bash):   CC="python -m ziglang cc" PY=python sh firmware/tests/host/build.sh
#                         (pip install ziglang; the python of a venv with the stack installed:
#                          pip install -e "./security[tools]" -e ./gateway)
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
FW=$(cd "$HERE/../.." && pwd)
CC=${CC:-cc}
PY=${PY:-python3}
OUT=${OUT:-$HERE/build}
mkdir -p "$OUT"
# gnu11: what the ARM GCC / ESP-IDF builds use; warnings are errors
FLAGS="-std=gnu11 -O2 -Wall -Wextra -Werror -Wshadow -Wconversion -Wno-sign-conversion \
  -I$FW/common/uart_proto -I$FW/esp32/node/main -I$FW/stm32/node/app -I$HERE"
UP="$FW/common/uart_proto/uart_proto.c"
WIN="$FW/esp32/node/main/window.c"
CTL="$FW/stm32/node/app/control.c"
APP="$FW/stm32/node/app/node_app.c"
SENS="$FW/stm32/node/app/sensors.c"
LOGIC="$FW/esp32/node/main/node_logic.c"
EXE=""
case "$CC" in *zig*) EXE=".exe" ;; esac
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) EXE=".exe" ;; esac

$CC $FLAGS "$HERE/test_uart.c" "$UP" -o "$OUT/test_uart$EXE" -lm
$CC $FLAGS "$HERE/test_window.c" "$UP" "$WIN" -o "$OUT/test_window$EXE" -lm
$CC $FLAGS -DWIN_JSON_MAX=40 "$HERE/test_window.c" "$UP" "$WIN" -o "$OUT/test_window_small$EXE" -lm
$CC $FLAGS "$HERE/test_control.c" "$UP" "$CTL" -o "$OUT/test_control$EXE" -lm
$CC $FLAGS "$HERE/test_stm32_app.c" "$UP" "$CTL" "$APP" "$SENS" -o "$OUT/test_stm32_app$EXE" -lm
$CC $FLAGS "$HERE/test_esp32_app.c" "$UP" "$LOGIC" -o "$OUT/test_esp32_app$EXE" -lm
$CC $FLAGS "$HERE/fuzz_setpoint.c" "$UP" "$LOGIC" -o "$OUT/fuzz_setpoint$EXE" -lm
$CC $FLAGS -I"$FW/config" "$HERE/test_board_config.c" "$SENS" -o "$OUT/test_board_config$EXE" -lm
$CC $FLAGS "$HERE/test_platform_logic.c" "$UP" "$CTL" "$APP" "$FW/stm32/node/app/status_led.c" "$FW/stm32/node/app/relay_window.c" -o "$OUT/test_platform_logic$EXE" -lm
$CC $FLAGS "$HERE/host_window.c" "$UP" "$WIN" -o "$OUT/host_window$EXE" -lm
echo "built in $OUT"

fail=0
"$OUT/test_uart$EXE" || fail=1
"$OUT/test_window$EXE" || fail=1
"$OUT/test_window_small$EXE" || fail=1
"$OUT/test_control$EXE" || fail=1
"$OUT/test_stm32_app$EXE" || fail=1
"$OUT/test_esp32_app$EXE" || fail=1
"$OUT/fuzz_setpoint$EXE" 300000 || fail=1
"$OUT/test_board_config$EXE" || fail=1
"$OUT/test_platform_logic$EXE" || fail=1
$PY "$HERE/gen_uart_vectors.py" --check || fail=1
$PY "$HERE/check_window.py" "$OUT/host_window$EXE" --windows 600 || fail=1
$PY "$HERE/check_fake_stm32.py" "$OUT/host_window$EXE" || fail=1
if [ "$fail" -eq 0 ]; then echo "ALL HOST TESTS PASS"; else echo "HOST TESTS FAILED"; fi
exit "$fail"
