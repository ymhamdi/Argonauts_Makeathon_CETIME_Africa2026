#!/usr/bin/env sh
# Dev PKI for NATS/MQTT TLS: a local CA + one server certificate (ECDSA P-256, which
# the ESP32's mbedTLS supports). Output: infra/nats/certs/ (gitignored).
#
#   NATS_HOSTS="localhost,nats,127.0.0.1,192.168.1.42" ./infra/gen-certs.sh
#
# Put the laptop's LAN IP in NATS_HOSTS so the ESP32 can verify the server.
# The CA is reused if it exists (devices keep trusting it); the server cert is renewed.
# Flash infra/nats/certs/ca.pem (public) into the ESP32 firmware; never ship *.key.
set -eu
export MSYS_NO_PATHCONV=1   # keep "/CN=..." intact under Git Bash on Windows
umask 077

HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$HERE/nats/certs"
ENVF="$HERE/.env"
if [ -z "${NATS_HOSTS:-}" ] && [ -f "$ENVF" ]; then
  NATS_HOSTS=$(sed -n 's/^NATS_HOSTS=//p' "$ENVF" | tail -n 1 | tr -d '\r"')
fi
HOSTS=${NATS_HOSTS:-localhost,nats,127.0.0.1}
DAYS=${CERT_DAYS:-397}
mkdir -p "$OUT"
cd "$OUT"

if [ ! -f ca.key ]; then
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out ca.key
  openssl req -x509 -new -key ca.key -sha256 -days 1825 -subj "/O=ARGONAUTS/CN=ARGONAUTS dev CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" -out ca.pem
  echo "created dev CA: $OUT/ca.pem"
else
  echo "reusing dev CA: $OUT/ca.pem"
fi

SAN=""
OLDIFS=$IFS; IFS=,
for h in $HOSTS; do
  h=$(echo "$h" | tr -d ' ')
  [ -z "$h" ] && continue
  case "$h" in
    *[!0-9.]*) SAN="${SAN:+$SAN,}DNS:$h" ;;
    *)         SAN="${SAN:+$SAN,}IP:$h" ;;
  esac
done
IFS=$OLDIFS

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out server.key
openssl req -new -key server.key -subj "/O=ARGONAUTS/CN=argonauts-nats" -out server.csr
cat > server.ext <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyAgreement
extendedKeyUsage=serverAuth
subjectAltName=$SAN
EOF
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial \
  -days "$DAYS" -sha256 -extfile server.ext -out server.pem
rm -f server.csr server.ext
chmod 600 ca.key server.key
chmod 644 ca.pem server.pem
openssl verify -CAfile ca.pem server.pem
echo "server cert SAN: $SAN"
