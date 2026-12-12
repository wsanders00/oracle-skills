#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
command -v rg >/dev/null || { echo "Scan failed: rg is required." >&2; exit 2; }
cd "$ROOT_DIR"

echo "Scanning for obvious secret and internal-provenance patterns..."

if MATCHES="$(rg --files-with-matches --hidden \
  --glob '!.git' \
  --glob '!/tests/redaction_scan.sh' \
  '(/Users/[^[:space:]]+|/home/[^[:space:]]+|dashboard\.localhost|Local pre-PR|pre-PR|IAM_PASSWORD=|IAM_APP_CLIENT_SECRET=|^[[:space:]]*-----BEGIN (RSA |EC |OPENSSH |)PRIVATE KEY-----|ocid1\.(vaultsecret|certificate|user|tenancy)\.oc1\.|idcscs-|refresh_token|client_secret)' .)"; then
  printf '%s\n' "$MATCHES"
  echo "Potential secret material found. Review before sharing."
  exit 1
else
  STATUS=$?
fi

if [[ "$STATUS" -ne 1 ]]; then
  echo "Scan failed: rg exited with status $STATUS; no clean result is available." >&2
  exit 2
fi
echo "No obvious secret or internal-provenance patterns found."
