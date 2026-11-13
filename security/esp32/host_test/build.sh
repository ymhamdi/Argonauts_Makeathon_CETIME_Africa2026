#!/usr/bin/env sh
# Build the argonauts_sign component for the host (stubbed NVS/FreeRTOS/log) so the C
# output can be checked by the Python verifier (security/tests/test_esp32_host.py).
#
#   Linux/macOS: apt install libsodium-dev (or brew install libsodium); ./build.sh
#   Windows:     CC="python -m ziglang cc -target x86_64-windows-gnu" \
#                SODIUM_DIR=/path/to/libsodium-win64 ./build.sh
#   then:        ARGO_HOST_SIGN=$PWD/host_sign pytest ../../tests/test_esp32_host.py
set -eu
cd "$(dirname "$0")"
CC=${CC:-cc}
OUT=${OUT:-./host_sign}
if [ -n "${SODIUM_DIR:-}" ]; then
  SODIUM_CFLAGS="-DSODIUM_STATIC -I$SODIUM_DIR/include"
  SODIUM_LIBS="$SODIUM_DIR/lib/libsodium.a"
else
  SODIUM_CFLAGS=""
  SODIUM_LIBS="-lsodium"
fi
# gnu17 = ESP-IDF default C standard
$CC -std=gnu17 -O2 -Wall -Wextra -Werror $SODIUM_CFLAGS \
  -Istubs -I../components/argonauts_sign/include \
  ../components/argonauts_sign/argonauts_sign.c host_stubs.c host_main.c \
  $SODIUM_LIBS -o "$OUT"
echo "built $OUT"
