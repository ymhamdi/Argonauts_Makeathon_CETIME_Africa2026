#!/usr/bin/env sh
# sign_check on a PC: firmware/esp32/sign_check/main/sign_check.c and the argonauts_sign
# component, both unchanged, built with the host C compiler and libsodium, then run.
# Exit 0 only if the program prints "SIGN_CHECK RESULT: N/N vectors match".
#
#   Linux / WSL:  apt install libsodium-dev; sh firmware/esp32/sign_check/host/build.sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
SP="$HERE/../../sign_packet"
CC=${CC:-cc}
OUT=${OUT:-$HERE/build}
mkdir -p "$OUT"
# gnu17 = the ESP-IDF default; this directory's stubs first (FreeRTOS tick, task, esp_timer)
$CC -std=gnu17 -O2 -Wall -Wextra -Werror -I"$HERE/stubs" -I"$SP/host_test/stubs" \
  -I"$SP/components/argonauts_sign/include" -I"$SP/test_vectors" \
  "$HERE/../main/sign_check.c" "$HERE/host_main.c" "$SP/components/argonauts_sign/argonauts_sign.c" \
  "$SP/host_test/host_stubs.c" -lsodium -o "$OUT/sign_check_host"
"$OUT/sign_check_host" | tee "$OUT/sign_check_host.txt"
grep -Eq 'SIGN_CHECK RESULT: ([0-9]+)/\1 vectors match' "$OUT/sign_check_host.txt"
