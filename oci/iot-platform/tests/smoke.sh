#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-${TMPDIR:-/tmp}/oci-iot-platform-pycache}"

required_files=(
  "$ROOT_DIR/SKILL.md"
  "$ROOT_DIR/agents/openai.yaml"
  "$ROOT_DIR/scripts/derive_domain_context.sh"
  "$ROOT_DIR/scripts/twin_tools.py"
  "$ROOT_DIR/scripts/model_relationships.py"
  "$ROOT_DIR/scripts/model_spec_index.py"
  "$ROOT_DIR/templates/adapter.default.template.json"
  "$ROOT_DIR/templates/instance.template.json"
  "$ROOT_DIR/templates/model.temperature-sensor.template.json"
  "$ROOT_DIR/templates/publish-curl.template.sh"
  "$ROOT_DIR/references/cli-workflows.md"
  "$ROOT_DIR/references/data-access.md"
  "$ROOT_DIR/references/mcp-optional-use.md"
  "$ROOT_DIR/references/operator-authentication.md"
  "$ROOT_DIR/references/modeling-guidance.md"
  "$ROOT_DIR/references/model-relationships.md"
  "$ROOT_DIR/references/platform-surface.md"
  "$ROOT_DIR/references/resilience-guidance.md"
  "$ROOT_DIR/references/release-validation.md"
  "$ROOT_DIR/flow-runtime/references/flow-runtime.md"
  "$ROOT_DIR/flow-runtime/references/safety-and-live-gates.md"
  "$ROOT_DIR/flow-runtime/scripts/verify-portable.mjs"
)

echo "[1/7] required file check"
for path in "${required_files[@]}"; do
  if [[ ! -f "$path" ]]; then
    echo "Missing required file: $path" >&2
    exit 1
  fi
done

echo "[2/7] skill metadata check"
rg -n '^name: oci-iot-platform$' "$ROOT_DIR/SKILL.md" >/dev/null
rg -n '^description:' "$ROOT_DIR/SKILL.md" >/dev/null

echo "[3/7] resilience guidance coverage check"
rg -n 'references/resilience-guidance\.md' "$ROOT_DIR/SKILL.md" >/dev/null
rg -n -i 'bounded|pagination|--limit' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'lifecycle' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'gateway' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'relationship' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'work.request|work-request' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'publish|rejected' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n 'inboundEnvelope\.referenceEndpoint' "$ROOT_DIR/references/cli-workflows.md" "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n '404 Not Found' "$ROOT_DIR/references/cli-workflows.md" "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n 'REFERENCE_ENDPOINT' "$ROOT_DIR/templates/publish-curl.template.sh" >/dev/null
if rg -n 'TOPIC' "$ROOT_DIR/templates/publish-curl.template.sh" >/dev/null; then
  echo "Publish template should use REFERENCE_ENDPOINT, not TOPIC." >&2
  exit 1
fi
rg -n -i 'raw.command|raw-command' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'sdk.*cli|cli.*sdk' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n -i 'mcp.*optional|optional.*mcp' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n 'references/mcp-optional-use\.md' "$ROOT_DIR/SKILL.md" >/dev/null
rg -n -i 'fallback|cli|sdk' "$ROOT_DIR/references/mcp-optional-use.md" >/dev/null
rg -n -i 'connectivity_type|gateways|INDIRECT|GATEWAY' "$ROOT_DIR/references/mcp-optional-use.md" >/dev/null
rg -n 'never use `INDIRECT` as a shortcut' "$ROOT_DIR/SKILL.md" >/dev/null
rg -n 'do not assume `INDIRECT` connectivity' "$ROOT_DIR/references/resilience-guidance.md" >/dev/null
rg -n 'Do not default to `INDIRECT` connectivity' "$ROOT_DIR/references/cli-workflows.md" >/dev/null
rg -n 'OCI_IOT_AUTH_TYPE=api_key' "$ROOT_DIR/references/mcp-optional-use.md" >/dev/null
# These public/fork contracts must stay distinct; the generic CLI mention above
# cannot establish which implementation exposes the optional runtime tools.
python3 - "$ROOT_DIR/references/mcp-optional-use.md" <<'PY_MCP'
import re, sys
from pathlib import Path
text = Path(sys.argv[1]).read_text(encoding="utf-8")
auth = text.split("## Auth Mode Pinning\n", 1)[1].split("\n## ", 1)[0]
example = re.search(r"```bash\n(.*?)\n```", auth, re.S).group(1)
assert "OCI_IOT_AUTH_TYPE=api_key" in example and "OCI_MCP_AUTH_TYPE=" not in example
assert "cdea374d50c230c221fe4ea306fcd953b3977ef9" in auth
fork = auth.split("8efe88db7db9beaeea4145fc6ab49d2efa4efb54", 1)[1]
assert "OCI_MCP_AUTH_TYPE" in fork and "OCI_IOT_AUTH_TYPE" in fork and "alias" in fork
runtime = text.split("## Optional Flow Runtime Reads\n", 1)[1].split("\n## ", 1)[0]
assert re.search(r"absent.*public main", runtime)
assert re.search(r"CLI/SDK\s+fallback", runtime)
assert "advertised schema" in runtime
PY_MCP
rg -n -i 'snapshot|historized|raw-command|rejected' "$ROOT_DIR/references/mcp-optional-use.md" >/dev/null
rg -n 'references/platform-surface\.md' "$ROOT_DIR/SKILL.md" >/dev/null
rg -n -i 'domain group|digital twin model|digital twin adapter|digital twin instance|relationship|work request|raw commands|Data API' "$ROOT_DIR/references/platform-surface.md" >/dev/null
rg -n -i 'configure-apex-data-access|configure-direct-data-access|configure-ords-data-access|change-data-retention-period|MQTTs' "$ROOT_DIR/references/platform-surface.md" "$ROOT_DIR/references/cli-workflows.md" "$ROOT_DIR/references/data-access.md" >/dev/null
rg -n -i 'snapshotData|rawData|historizedData|rejectedData|rawCommandData' "$ROOT_DIR/references/data-access.md" >/dev/null
rg -n -- '--auth' "$ROOT_DIR/scripts/derive_domain_context.sh" >/dev/null
rg -n 'OCI_CLI_GLOBAL_ARGS' "$ROOT_DIR/references/cli-workflows.md" >/dev/null
rg -n -- '--auth "<oci_cli_auth>"' "$ROOT_DIR/references/cli-workflows.md" >/dev/null
rg -n 'flow-runtime list' "$ROOT_DIR/references/cli-workflows.md" >/dev/null
rg -n -- '--compartment-id <target_compartment_ocid>' "$ROOT_DIR/references/cli-workflows.md" >/dev/null
if rg -n -- '--file ' "$ROOT_DIR/references/cli-workflows.md" >/dev/null; then
  echo "Unsupported OCI CLI --file option found in CLI workflows; use --from-json or parameter-specific file:// inputs." >&2
  exit 1
fi
if rg -n 'lastValue' "$ROOT_DIR/templates/adapter.default.template.json" "$ROOT_DIR/templates/publish-curl.template.sh" >/dev/null; then
  echo "Adapter and publish templates should use the same scalar temperature payload shape." >&2
  exit 1
fi

rg -n -- '--region' "$ROOT_DIR/scripts/derive_domain_context.sh" >/dev/null
rg -n 'resource with GET' "$ROOT_DIR/references/cli-workflows.md" >/dev/null

echo "[4/7] bootstrap helper syntax check"
bash -n "$ROOT_DIR/scripts/derive_domain_context.sh"

echo "[5/7] twin tool syntax and help checks"
python3 -m py_compile "$ROOT_DIR/scripts/twin_tools.py"
python3 "$ROOT_DIR/scripts/twin_tools.py" --help >/dev/null
python3 "$ROOT_DIR/scripts/twin_tools.py" telemetry-template \
  --device-id test-device \
  --twin-id test-twin \
  --metric temperature=21.5 >/dev/null

echo "[6/7] template sanity check"
python3 -m json.tool "$ROOT_DIR/templates/adapter.default.template.json" >/dev/null
python3 -m json.tool "$ROOT_DIR/templates/instance.template.json" >/dev/null
python3 -m json.tool "$ROOT_DIR/templates/model.temperature-sensor.template.json" >/dev/null
bash -n "$ROOT_DIR/templates/publish-curl.template.sh"

echo "[7/7] managed Flow Runtime offline contract"
node "$ROOT_DIR/flow-runtime/scripts/verify-portable.mjs"

echo "smoke checks passed"
