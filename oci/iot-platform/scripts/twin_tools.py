#!/usr/bin/env python3
"""Utility helpers for OCI IoT digital twin JSON workflows."""

import argparse
import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR, localcontext
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OCI IoT twin JSON utilities")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_last = subparsers.add_parser("last-known", help="Find latest observation")
    p_last.add_argument("--input", required=True, help="Input JSON file path")
    p_last.add_argument("--device-key", default=None, help="Key with device ID; requires --device-id")
    p_last.add_argument("--device-id", default=None, help="Filter by device ID; requires --device-key")
    p_last.add_argument(
        "--timestamp-key",
        default="timestamp",
        help="Timestamp key path (supports dot notation)",
    )
    p_last.add_argument(
        "--value-key",
        default=None,
        help="Value key path to highlight (supports dot notation)",
    )

    p_offline = subparsers.add_parser("offline", help="List offline devices")
    p_offline.add_argument("--input", required=True, help="Input JSON file path")
    p_offline.add_argument(
        "--device-key",
        default="deviceId",
        help="Key containing device identifier",
    )
    p_offline.add_argument(
        "--timestamp-key",
        default="lastSeen",
        help="Timestamp key path (supports dot notation)",
    )
    p_offline.add_argument(
        "--threshold-minutes",
        type=float,
        required=True,
        help="Offline threshold in minutes",
    )
    p_offline.add_argument(
        "--now",
        default=None,
        help="Reference UTC time (ISO8601). Defaults to current UTC.",
    )

    p_template = subparsers.add_parser(
        "telemetry-template", help="Generate telemetry payload JSON"
    )
    p_template.add_argument("--device-id", required=True, help="Device identifier")
    p_template.add_argument("--twin-id", required=True, help="Twin identifier")
    p_template.add_argument(
        "--metric",
        action="append",
        default=[],
        help="Metric key=value pair; can be repeated",
    )
    p_template.add_argument(
        "--output", default=None, help="Optional output file path for JSON"
    )

    return parser.parse_args()


def load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def iter_records(payload: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(payload, list):
        for item in payload:
            yield from iter_records(item)
    elif isinstance(payload, dict):
        # An envelope contains supported containers plus optional, typed ORDS/
        # OCI response metadata. Other siblings (or wrong types) make a real record,
        # preserving application data/items/records fields without schema guesses.
        # A record exactly matching this wrapper shape is inherently ambiguous
        # and follows the envelope convention; arbitrary envelopes are not inferred.
        containers = ("data", "items", "records")
        paging_types = {"hasMore": bool, "limit": int, "offset": int,
                        "count": int, "links": list}
        is_envelope = any(key in containers for key in payload) and all(
            (key in containers and isinstance(value, (list, dict)))
            or (key in paging_types and type(value) is paging_types[key])
            or (key in ("opc-next-page", "opc_next_page")
                and (value is None or isinstance(value, str)))
            for key, value in payload.items()
        )
        is_oci_content = (payload.keys() == {"data", "etag"}
                          and isinstance(payload["data"], (dict, list))
                          and isinstance(payload["etag"], str))
        if is_envelope or is_oci_content:
            for key, value in payload.items():
                if key in containers:
                    yield from iter_records(value)
        elif payload:
            yield payload


def get_key_path(data: Dict[str, Any], path: Optional[str]) -> Any:
    if not path:
        return None
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        if part not in current:
            return None
        current = current[part]
    return current


def parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except (ValueError, OverflowError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


# Keep the date and whole-second fields in a form fromisoformat can validate.
_ISO_CLOCK = re.compile(
    r"(?P<clock>(?:\d{4}-?\d{2}-?\d{2}|\d{4}-?W\d{2}(?:-?\d)?).[\d:]+)"
    r"(?:[.,](?P<fraction>\d+))?"
    r"(?:(?P<offset>[+-][\d:]+)(?:[.,](?P<offset_fraction>\d+))?|Z)?",
    re.ASCII | re.DOTALL,
)


def observation_instant(value: Any) -> Optional[Tuple[datetime, str]]:
    utc = parse_time(value)
    if utc is None:
        return None
    match = _ISO_CLOCK.fullmatch(value.strip())
    if match is None:
        return utc, ""

    digits = match["fraction"] or ""
    offset_digits = match["offset_fraction"]
    if offset_digits:
        # Apply both fractions to the whole UTC second before rounding to
        # datetime's microseconds. An offset can carry into an adjacent second.
        base = parse_time(match["clock"] + match["offset"])
        if base is None:
            return None
        with localcontext() as ctx:
            ctx.prec = max(len(digits), len(offset_digits)) + 2
            clock_fraction = Decimal("0." + (digits or "0"))
            offset_fraction = Decimal(match["offset"][0] + "0." + offset_digits)
            fraction = clock_fraction - offset_fraction
            carry = int(fraction.to_integral_value(rounding=ROUND_FLOOR))
            digits = format(fraction - carry, "f").partition(".")[2]
        try:
            utc = (base + timedelta(seconds=carry)).replace(microsecond=int(digits[:6].ljust(6, "0")))
        except OverflowError:
            return None

    # At equal UTC microseconds, canonical decimal tails sort lexically.
    return utc, digits[6:].rstrip("0")


def cmd_last_known(args: argparse.Namespace) -> int:
    payload = load_json(args.input)
    latest: Optional[Dict[str, Any]] = None
    latest_instant: Optional[Tuple[datetime, str]] = None
    for record in iter_records(payload):
        if args.device_key and args.device_id:
            if str(get_key_path(record, args.device_key)) != args.device_id:
                continue
        instant = observation_instant(get_key_path(record, args.timestamp_key))
        if instant is None:
            continue
        if latest_instant is None or instant > latest_instant:
            latest_instant = instant
            latest = record

    if latest_instant is None:
        print(
            json.dumps(
                {"error": "No record matched filter or timestamp was unparsable"},
                indent=2,
            )
        )
        return 1

    utc, tail = latest_instant
    timestamp = utc.isoformat()
    if tail:
        clock = utc.replace(tzinfo=None).isoformat(timespec="microseconds")
        timestamp = f"{clock}{tail}+00:00"
    result: Dict[str, Any] = {
        "latest_timestamp": timestamp,
        "record": latest,
    }
    if args.value_key:
        result["selected_value"] = get_key_path(latest, args.value_key)

    print(json.dumps(result, indent=2))
    return 0


def cmd_offline(args: argparse.Namespace) -> int:
    payload = load_json(args.input)
    now = parse_time(args.now) if args.now else datetime.now(timezone.utc)
    if now is None:
        raise SystemExit("--now must be ISO8601")
    if not math.isfinite(args.threshold_minutes) or args.threshold_minutes < 0:
        raise SystemExit("--threshold-minutes must be a finite non-negative number")
    threshold_seconds = args.threshold_minutes * 60.0
    latest_by_device: Dict[str, datetime] = {}
    records_total = 0
    records_evaluated = 0
    records_skipped = 0
    future_records = 0

    for record in iter_records(payload):
        records_total += 1
        device_id = get_key_path(record, args.device_key)
        last_seen_raw = get_key_path(record, args.timestamp_key)
        last_seen = parse_time(last_seen_raw)
        usable_device_id = (
            isinstance(device_id, str) and bool(device_id.strip())
        ) or (
            not isinstance(device_id, bool)
            and isinstance(device_id, (int, float))
            and (isinstance(device_id, int) or math.isfinite(device_id))
        )
        is_future = last_seen is not None and last_seen > now
        if not usable_device_id or last_seen is None or is_future:
            records_skipped += 1
            if is_future:
                future_records += 1
            continue
        records_evaluated += 1
        device_key = str(device_id)
        existing = latest_by_device.get(device_key)
        if existing is None or last_seen > existing:
            latest_by_device[device_key] = last_seen

    offline_devices: List[Dict[str, Any]] = []
    for device_key, last_seen in latest_by_device.items():
        age_seconds = (now - last_seen).total_seconds()
        if age_seconds >= threshold_seconds:
            offline_devices.append(
                {
                    "device_id": device_key,
                    "last_seen": last_seen.isoformat(),
                    "minutes_since_seen": round(age_seconds / 60.0, 2),
                }
            )

    devices_evaluated = len(latest_by_device)
    coverage_status = (
        "unknown" if devices_evaluated == 0
        else "partial" if records_skipped
        else "complete"
    )
    result = {
        "evaluated_at": now.isoformat(),
        "threshold_minutes": args.threshold_minutes,
        "offline_count": len(offline_devices),
        "offline_devices": offline_devices,
        "coverage": {
            "scope": "recognized_records",
            "status": coverage_status,
            "records_total": records_total,
            "records_evaluated": records_evaluated,
            "records_skipped": records_skipped,
            "future_records": future_records,
            "devices_evaluated": devices_evaluated,
        },
    }
    print(json.dumps(result, indent=2))
    return 0 if coverage_status == "complete" else 2


def parse_metric(items: List[str]) -> Dict[str, Any]:
    metrics: Dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"Invalid metric '{item}'. Expected key=value.")
        key, raw = item.split("=", 1)
        key = key.strip()
        raw = raw.strip()
        if not key:
            raise SystemExit("Metric key cannot be empty.")
        try:
            value: Any = int(raw)
        except ValueError:
            try:
                value = float(raw)
            except ValueError:
                value = raw
            else:
                if not math.isfinite(value):
                    raise SystemExit(f"Metric '{key}' must be finite.")
        metrics[key] = value
    return metrics


def cmd_telemetry_template(args: argparse.Namespace) -> int:
    payload = {
        "deviceId": args.device_id,
        "digitalTwinId": args.twin_id,
        "observedAt": datetime.now(timezone.utc).isoformat(),
        "metrics": parse_metric(args.metric),
    }
    try:
        rendered = json.dumps(payload, indent=2, allow_nan=False)
    except ValueError as exc:
        raise SystemExit(f"Unable to serialize telemetry JSON: {exc}")
    if args.output:
        out_path = Path(args.output)
        out_path.write_text(rendered + "\n", encoding="utf-8")
        print(f"Wrote {out_path}")
    else:
        print(rendered)
    return 0


def main() -> int:
    args = parse_args()
    if args.command == "last-known":
        has_key = args.device_key is not None
        has_id = args.device_id is not None
        if has_key != has_id or (has_key and (not args.device_key.strip() or not args.device_id.strip())):
            raise SystemExit("last-known requires both nonblank --device-key and --device-id, or neither")
        return cmd_last_known(args)
    if args.command == "offline":
        return cmd_offline(args)
    if args.command == "telemetry-template":
        return cmd_telemetry_template(args)
    raise SystemExit(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
