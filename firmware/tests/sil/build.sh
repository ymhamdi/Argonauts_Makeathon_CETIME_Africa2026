#!/usr/bin/env sh
# fwnode: one board (STM32 + ESP32) from the firmware's own portable C and the signing
# component, as a PC process for virtual_board.py. Linux / WSL: apt install libsodium-dev.
#   sh firmware/tests/sil/build.sh            -> firmware/tests/sil/build/fwnode
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
FW=$(cd "$HERE/../.." && pwd)
SP="$FW/esp32/sign_packet"
CC=${CC:-cc}
OUT=${OUT:-$HERE/build}
mkdir -p "$OUT"
$CC -std=gnu11 -O2 -Wall -Wextra -Werror -Wshadow \
  -I"$FW/common/uart_proto" -I"$FW/esp32/node/main" -I"$FW/stm32/node/app" \
  -I"$SP/host_test/stubs" -I"$SP/components/argonauts_sign/include" \
  "$HERE/fwnode.c" "$FW/common/uart_proto/uart_proto.c" "$FW/stm32/node/app/control.c" \
  "$FW/stm32/node/app/node_app.c" "$FW/esp32/node/main/window.c" "$FW/esp32/node/main/node_logic.c" \
  "$SP/components/argonauts_sign/argonauts_sign.c" "$SP/host_test/host_stubs.c" -lsodium -lm -o "$OUT/fwnode"
echo "built $OUT/fwnode"
