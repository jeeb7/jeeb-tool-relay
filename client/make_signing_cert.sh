#!/bin/sh
# Creates a self-signed code-signing certificate called "Roblox Chat Relay Dev" in your login keychain.
# build_mac.sh signs the app with it, so macOS keeps the app's Input Monitoring permission across rebuilds.
# It only lives on this Mac and is only used to sign this app.
set -e
NAME="Roblox Chat Relay Dev"
if security find-identity -p codesigning | grep -q "\"$NAME\""; then
  echo "\"$NAME\" already exists."; exit 0
fi
# macOS's own LibreSSL writes a .p12 the keychain can import (Homebrew OpenSSL 3/4 formats may not import).
OPENSSL=/usr/bin/openssl
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cat > "$TMP/cert.cnf" <<EOF
[req]
distinguished_name = dn
prompt = no
x509_extensions = ext
[dn]
CN = $NAME
[ext]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
EOF
$OPENSSL req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$TMP/cert.cnf" \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" 2>/dev/null
PASS=$($OPENSSL rand -hex 16)
$OPENSSL pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" -name "$NAME" -out "$TMP/id.p12" -passout "pass:$PASS"
security import "$TMP/id.p12" -k "$HOME/Library/Keychains/login.keychain-db" -P "$PASS" -T /usr/bin/codesign
echo
security find-identity -p codesigning | grep "$NAME" && echo "Done: \"$NAME\" is ready for signing."
