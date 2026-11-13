#!/usr/bin/env sh
# Build the argonauts_sign component for the host (stubbed NVS/FreeRTOS/log) so the C
# output can be checked against the Python reference:
#   host_sign     sign_packet() with a simulated NVS  -> security/tests/test_esp32_host.py
#   host_vectors  C <-> Python test vectors           -> security/tests/test_sign_vectors.py
#
#   Linux/macOS: apt install libsodium-dev (or brew install libsodium); ./build.sh
#   Windows:     CC="python -m ziglang cc -target x86_64-windows-gnu" #                SODIUM_DIR=/path/to/libsodium-win64 ./build.sh
#   then:        ./host_vectors        (exit 0 = every vector matches Python)
#                ARGO_HOST_SIGN=$PWD/host_sign ARGO_HOST_VECTORS=$PWD/host_vectors #                  pytest ../../../../security/tests/test_esp32_host.py ../../../../security/tests/test_sign_vectors.py
set -eu
cd "$(dirname "$0")"
CC=${CC:-cc}
OUT=${OUT:-./host_sign}
OUT_VECTORS=${OUT_VECTORS:-./host_vectors}
if [ -n "${SODIUM_DIR:-}" ]; then
  SODIUM_CFLAGS="-DSODIUM_STATIC -I$SODIUM_DIR/include"
  SODIUM_LIBS="$SODIUM_DIR/lib/libsodium.a"
else
  SODIUM_CFLAGS=""
  SODIUM_LIBS="-lsodium"
fi
# gnu17 = ESP-IDF default C standard
FLAGS="-std=gnu17 -O2 -Wall -Wextra -Werror $SODIUM_CFLAGS -Istubs -I../components/argonauts_sign/include"
$CC $FLAGS ../components/argonauts_sign/argonauts_sign.c host_stubs.c host_main.c $SODIUM_LIBS -o "$OUT"
echo "built $OUT"
$CC $FLAGS ../components/argonauts_sign/argonauts_sign.c host_stubs.c host_vectors.c $SODIUM_LIBS -o "$OUT_VECTORS"
echo "built $OUT_VECTORS"
