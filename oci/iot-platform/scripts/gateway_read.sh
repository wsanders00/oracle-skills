#!/usr/bin/env bash
# Source from Bash; definitions only, with no acquisition during sourcing.
# gateway_read ADAPTER_NAME PROPERTY_PATH TIMESTAMP_PATH [ADAPTER_PAGES] [GATEWAY_PAGES]
# read_selected_twin TWIN_OCID PROPERTY_PATH TIMESTAMP_PATH
# Requires the caller's OCI_CLI_GLOBAL_ARGS array, OCI_REGION and IOT_DOMAIN_ID
# (domain only for discovery). Returns 0 success, 1 no match/reading, 2 unknown/error.
_iot_scan_gateway_candidates() {
  local kind="$1" budget="$2" next='' reason=budget pages=0
  local inspected=0 page_rows summary token match_count
  local -a page_args=() seen=() filters=()
  [ -d "${GATEWAY_TASK_DIR:-}" ] || return 2
  if [ "$kind" = digital-twin-adapter ]; then
    filters=(--display-name "$ADAPTER_NAME")
  else
    filters=(--connectivity-type GATEWAY)
  fi
  printf '[]\n' >"$GATEWAY_TASK_DIR/matches.json" || return 2
  while [ "$pages" -lt "$budget" ]; do
    pages=$((pages + 1))
    # --limit and --all can follow page tokens inside the CLI, hiding empty pages.
    if ! oci "${OCI_CLI_GLOBAL_ARGS[@]}" --region "$OCI_REGION" iot "$kind" list \
        --iot-domain-id "$IOT_DOMAIN_ID" "${filters[@]}" \
        "${page_args[@]}" --output json >"$GATEWAY_TASK_DIR/page.json" \
        2>"$GATEWAY_TASK_DIR/service.error"; then
      reason=read_failed; break
    fi
    if ! jq -e -s --arg kind "$kind" --arg domain "$IOT_DOMAIN_ID" \
        --arg adapter "${ADAPTER_ID:-}" --arg name "$ADAPTER_NAME" '
      def identifier: type == "string" and length > 0;
      if length != 1 then error("expected one page") else .[0] end |
      if (.data.items | type) != "array" or
        ((."opc-next-page" != null) and (."opc-next-page" | type) != "string")
      then error("invalid page") else . end |
      if all(.data.items[];
        type == "object" and (.id | identifier) and
        (if $kind == "digital-twin-adapter" then
           (."display-name" | type == "string") and (."iot-domain-id" | identifier)
         else
           (."connectivity-type" | identifier) and has("digital-twin-adapter-id") and
           (."digital-twin-adapter-id" | . == null or identifier)
         end))
      then . else error("incomplete selection fields") end |
      {inspected: (.data.items | length), next: ."opc-next-page",
       matches: [.data.items[] | select(
         if $kind == "digital-twin-adapter" then
           ."display-name" == $name and ."iot-domain-id" == $domain
         else ."digital-twin-adapter-id" == $adapter and ."connectivity-type" == "GATEWAY"
         end) | {id, "display-name", "lifecycle-state", "digital-twin-adapter-id", "connectivity-type"}]}
      ' "$GATEWAY_TASK_DIR/page.json" >"$GATEWAY_TASK_DIR/projection.json" \
        2>"$GATEWAY_TASK_DIR/projection.error"; then
      reason=invalid_page; break
    fi
    page_rows=$(jq -er '.inspected' "$GATEWAY_TASK_DIR/projection.json") || return 2
    inspected=$((inspected + page_rows))
    jq -s '.[0] + .[1].matches | unique_by(.id)' \
      "$GATEWAY_TASK_DIR/matches.json" "$GATEWAY_TASK_DIR/projection.json" \
      >"$GATEWAY_TASK_DIR/merged.json" || return 2
    mv "$GATEWAY_TASK_DIR/merged.json" "$GATEWAY_TASK_DIR/matches.json" || return 2
    next=$(jq -r '.next // empty' "$GATEWAY_TASK_DIR/projection.json") || return 2
    if [ -z "$next" ]; then reason=complete; break; fi
    for token in "${seen[@]}"; do
      if [ "$token" = "$next" ]; then reason=repeated_token; break; fi
    done
    if [ "$reason" = repeated_token ]; then break; fi
    seen+=("$next")
    page_args=(--page "$next")
  done
  summary=$(jq --arg scan "$kind" --arg reason "$reason" \
    --argjson pages "$pages" --argjson inspected "$inspected" \
    '{scan:$scan, reason:$reason, pages:$pages, inspected:$inspected,
      distinct_ids: (map(.id)), matches:.}' "$GATEWAY_TASK_DIR/matches.json") || return 2
  printf '%s\n' "$summary" >&2
  [ "$reason" = complete ] || return 2
  match_count=$(jq -er 'length' "$GATEWAY_TASK_DIR/matches.json") || return 2
  case "$match_count" in
    0) return 1 ;;
    1) SCAN_ID=$(jq -er '.[0].id' "$GATEWAY_TASK_DIR/matches.json") || return 2 ;;
    *) return 2 ;;
  esac
}

# This subshell owns its temporary export; exit never terminates the caller.
read_selected_twin() (
  if [[ $# -ne 3 || -z ${1:-} || -z ${2:-} || -z ${3:-} || -z ${OCI_REGION:-} ]]; then
    printf 'Set OCI_REGION and supply the twin OCID, property path and timestamp path.\n' >&2
    exit 2
  fi
  umask 077
  TWIN_ID="$1"
  PROPERTY_KEY="$2"
  TIMESTAMP_KEY="$3"
  helper_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || exit 2
  CONTENT_TASK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/iot-twin-content.XXXXXX") || exit 2
  trap 'rm -r -- "$CONTENT_TASK_DIR"' EXIT
  # Consume only a successful, complete JSON response from this fresh directory.
  if ! oci "${OCI_CLI_GLOBAL_ARGS[@]}" --region "$OCI_REGION" iot digital-twin-instance get-content \
      --digital-twin-instance-id "$TWIN_ID" --should-include-metadata true --output json \
      >"$CONTENT_TASK_DIR/content.staged" 2>"$CONTENT_TASK_DIR/content.error"; then
    printf 'content GET failed; latest value and observation time unknown\n' >&2
    exit 2
  fi
  if ! jq -e -s 'length == 1 and (.[0] | type) == "object"' \
      "$CONTENT_TASK_DIR/content.staged" >/dev/null 2>"$CONTENT_TASK_DIR/content.error"; then
    printf 'content GET incomplete or invalid; no reading consumed\n' >&2
    exit 2
  fi
  mv "$CONTENT_TASK_DIR/content.staged" "$CONTENT_TASK_DIR/content.json" || exit 2
  python3 "$helper_dir/twin_tools.py" last-known \
    --input "$CONTENT_TASK_DIR/content.json" \
    --timestamp-key "$TIMESTAMP_KEY" --property-key "$PROPERTY_KEY"
)

gateway_read() (
  if [[ $# -lt 3 || $# -gt 5 || -z ${1:-} || -z ${2:-} || -z ${3:-}
        || -z ${OCI_REGION:-} || -z ${IOT_DOMAIN_ID:-} ]]; then
    printf 'Set OCI_REGION and IOT_DOMAIN_ID and supply the adapter name, property path and timestamp path.\n' >&2
    exit 2
  fi
  set -o pipefail
  umask 077
  GATEWAY_TASK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/iot-gateway-read.XXXXXX") || exit 2
  trap 'rm -r -- "$GATEWAY_TASK_DIR"' EXIT
  ADAPTER_NAME="$1"
  PROPERTY_KEY="$2"
  TIMESTAMP_KEY="$3"
  ADAPTER_PAGE_BUDGET="${4:-10}"
  GATEWAY_PAGE_BUDGET="${5:-10}"
  for budget in "$ADAPTER_PAGE_BUDGET" "$GATEWAY_PAGE_BUDGET"; do
    if [[ ! "$budget" =~ ^[1-9][0-9]*$ ]] || [ "${#budget}" -gt 4 ] || [ "$budget" -gt 1000 ]; then
      printf 'page budgets must be integers from 1 to 1000\n' >&2
      exit 2
    fi
  done
  _iot_scan_gateway_candidates digital-twin-adapter "$ADAPTER_PAGE_BUDGET" || exit $?
  ADAPTER_ID="$SCAN_ID"
  _iot_scan_gateway_candidates digital-twin-instance "$GATEWAY_PAGE_BUDGET" || exit $?
  read_selected_twin "$SCAN_ID" "$PROPERTY_KEY" "$TIMESTAMP_KEY"
)
