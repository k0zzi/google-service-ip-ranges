#!/bin/sh
# Runs before nginx starts (the official image's /docker-entrypoint.d mechanism).
# Generates a CA and a server certificate signed by it on first start.
set -eu

CERT_DIR="${CERT_DIR:-/certs}"

fail() { echo "[setup] ERROR: $*" >&2; exit 1; }
quiet() { if ! _out="$("$@" 2>&1)"; then echo "$_out" >&2; fail "command failed: $1 $2"; fi; }

mkdir -p "$CERT_DIR"
if [ ! -s "$CERT_DIR/server.crt" ] || [ ! -s "$CERT_DIR/server.key" ]; then
    CN="${CERT_CN:-google-service-ip-ranges}"
    echo "$CN" | grep -Eq '^[A-Za-z0-9.:-]+$' || fail "invalid CERT_CN: '$CN'"
    if echo "$CN" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$|:'; then san="IP:$CN"; else san="DNS:$CN"; fi
    for ip in $(echo "${CERT_IP:-}" | tr ',' ' '); do
        echo "$ip" | grep -Eq '^[0-9a-fA-F:.]+$' || fail "invalid value in CERT_IP: '$ip'"
        san="$san,IP:$ip"
    done
    [ -n "${CERT_IP:-}" ] || echo "[setup] WARNING: CERT_IP is not set; a firewall that connects by IP will reject the certificate."

    if [ ! -s "$CERT_DIR/ca.crt" ] || [ ! -s "$CERT_DIR/ca.key" ]; then
        echo "[setup] No CA found, generating one (3650 days)."
        quiet openssl req -x509 -newkey rsa:4096 -nodes -sha256 -days 3650 \
            -subj "/CN=google-service-ip-ranges CA" \
            -addext "basicConstraints=critical,CA:TRUE" \
            -addext "keyUsage=critical,keyCertSign,cRLSign" \
            -keyout "$CERT_DIR/ca.key" -out "$CERT_DIR/ca.crt"
        chmod 600 "$CERT_DIR/ca.key"
    fi

    echo "[setup] Generating the server certificate (825 days, CN=$CN, SAN=$san)."
    printf '%s\n' "basicConstraints=critical,CA:FALSE" \
        "keyUsage=critical,digitalSignature,keyEncipherment" \
        "extendedKeyUsage=serverAuth" \
        "subjectAltName=$san" > "$CERT_DIR/.server.ext"
    quiet openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$CN" \
        -keyout "$CERT_DIR/server.key" -out "$CERT_DIR/.server.csr"
    quiet openssl x509 -req -sha256 -days 825 -in "$CERT_DIR/.server.csr" \
        -CA "$CERT_DIR/ca.crt" -CAkey "$CERT_DIR/ca.key" -CAcreateserial \
        -extfile "$CERT_DIR/.server.ext" -out "$CERT_DIR/server.crt"
    rm -f "$CERT_DIR/.server.csr" "$CERT_DIR/.server.ext"
    chmod 600 "$CERT_DIR/server.key"
fi
echo "[setup] Ready."
