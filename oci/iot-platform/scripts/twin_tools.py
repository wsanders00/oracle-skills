#!/usr/bin/env python3
"""Utility helpers for OCI IoT digital twin JSON workflows."""

import argparse
import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, MAX_EMAX, MIN_EMIN, ROUND_FLOOR, localcontext
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


def decimal_minutes(value: str) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("threshold must be a number")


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
    selection = p_last.add_mutually_exclusive_group()
    selection.add_argument(
        "--value-key",
        default=None,
        help="Value key path to highlight (supports dot notation)",
    )
    selection.add_argument(
        "--property-key", default=None,
        help="Select observations with a present, non-null property (dot notation)",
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
        type=decimal_minutes,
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


# Normalize before parsing: Python 3.9/3.10 do not accept arbitrary fractions.
_ISO_CLOCK = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2}|\d{8}|\d{4}-W\d{2}(?:-\d)?|\d{4}W\d{2}\d?)"
    r"(?:.(?P<clock>\d{2}:\d{2}(?::\d{2})?|\d{2}(?:\d{2}){0,2})"
    r"(?:[.,](?P<fraction>\d+))?"
    r"(?:(?P<offset>[+-](?:\d{2}:\d{2}(?::\d{2})?|\d{2}(?:\d{2}){0,2}))"
    r"(?:[.,](?P<offset_fraction>\d+))?|Z)?)?",
    re.ASCII | re.DOTALL,
)


def observation_instant(value: Any) -> Optional[Tuple[datetime, str]]:
    if not isinstance(value, str):
        return None
    match = _ISO_CLOCK.fullmatch(value.strip())
    if match is None:
        return None
    date = match["date"].replace("-", "")
    clock = (match["clock"] or "00").replace(":", "").ljust(6, "0")
    offset = match["offset"]
    normalized_offset = "+00:00"
    if offset:
        parts = offset[1:].replace(":", "").ljust(6, "0")
        normalized_offset = f"{offset[0]}{parts[:2]}:{parts[2:4]}:{parts[4:]}"
    try:
        if "W" in date:
            date_part = datetime.fromisocalendar(int(date[:4]), int(date[5:7]),
                                               int(date[7:] or "1")).date().isoformat()
        else:
            date_part = f"{date[:4]}-{date[4:6]}-{date[6:]}"
        base = datetime.fromisoformat(
            f"{date_part}T{clock[:2]}:{clock[2:4]}:{clock[4:]}{normalized_offset}"
        ).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    digits = match["fraction"] or ""
    offset_digits = match["offset_fraction"]
    carry = 0
    if offset_digits:
        # Apply both fractions before splitting off datetime's microseconds.
        # An offset can carry into an adjacent second.
        with localcontext() as ctx:
            ctx.prec = max(len(digits), len(offset_digits)) + 2
            clock_fraction = Decimal("0." + (digits or "0"))
            offset_fraction = Decimal(offset[0] + "0." + offset_digits)
            fraction = clock_fraction - offset_fraction
            carry = int(fraction.to_integral_value(rounding=ROUND_FLOOR))
            digits = format(fraction - carry, "f").partition(".")[2]
    try:
        utc = (base + timedelta(seconds=carry)).replace(microsecond=int(digits[:6].ljust(6, "0")))
    except OverflowError:
        return None

    # At equal UTC microseconds, canonical decimal tails sort lexically.
    return utc, digits[6:].rstrip("0")


def render_instant(instant: Tuple[datetime, str]) -> str:
    utc, tail = instant
    if tail:
        return utc.replace(tzinfo=None).isoformat(timespec="microseconds") + tail + "+00:00"
    return utc.isoformat()


def usable_identifier(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip())) or (
        not isinstance(value, bool) and isinstance(value, (int, float))
        and (isinstance(value, int) or math.isfinite(value))
    )


def elapsed_seconds(later: Tuple[datetime, str], earlier: Tuple[datetime, str]) -> Decimal:
    delta = later[0] - earlier[0]
    with localcontext() as ctx:
        ctx.prec = max(len(later[1]), len(earlier[1])) + 40
        return (Decimal(delta.days * 86400 + delta.seconds)
                + Decimal(delta.microseconds) / 1000000
                + Decimal("0.000000" + (later[1] or "0"))
                - Decimal("0.000000" + (earlier[1] or "0")))


def cmd_last_known(args: argparse.Namespace) -> int:
    payload = load_json(args.input)
    latest: Optional[Dict[str, Any]] = None
    latest_instant: Optional[Tuple[datetime, str]] = None
    undated_count = 0
    first_undated: Optional[Dict[str, Any]] = None
    eligible = 0
    for record in iter_records(payload):
        if args.device_key and args.device_id:
            identifier = get_key_path(record, args.device_key)
            if not usable_identifier(identifier) or str(identifier) != args.device_id:
                continue
        if args.property_key and get_key_path(record, args.property_key) is None:
            continue
        eligible += 1
        instant = observation_instant(get_key_path(record, args.timestamp_key))
        if instant is None:
            if args.property_key:
                undated_count += 1
                if first_undated is None:
                    first_undated = record
            continue
        if latest_instant is None or instant > latest_instant:
            latest_instant = instant
            latest = record

    if args.property_key and undated_count:
        result: Dict[str, Any] = {
            "latest_overall_known": False,
            "ordering": {"status": "incomplete", "eligible_records": eligible,
                         "undated_records": undated_count},
        }
        if latest_instant is not None:
            result["latest_dated"] = {
                "selected_value": get_key_path(latest, args.property_key),
                "latest_timestamp": render_instant(latest_instant), "record": latest,
            }
        elif undated_count == 1:
            result.update(selected_value=get_key_path(first_undated, args.property_key),
                          latest_timestamp=None, record=first_undated)
        else:
            result["error"] = "Multiple property observations have unknown ordering; no winner selected"
        print(json.dumps(result, indent=2))
        return 2

    if latest_instant is None:
        print(
            json.dumps(
                {"error": ("No eligible property observation" if args.property_key else
                           "No record matched filter or timestamp was unparsable")},
                indent=2,
            )
        )
        return 1

    result = {
        "latest_timestamp": render_instant(latest_instant),
        "record": latest,
    }
    if args.value_key or args.property_key:
        result["selected_value"] = get_key_path(latest, args.value_key or args.property_key)

    print(json.dumps(result, indent=2))
    return 0


def cmd_offline(args: argparse.Namespace) -> int:
    payload = load_json(args.input)
    now = observation_instant(args.now) if args.now else (datetime.now(timezone.utc), "")
    if now is None:
        raise SystemExit("--now must be ISO8601")
    if (not args.threshold_minutes.is_finite()
            or not math.isfinite(float(args.threshold_minutes)) or args.threshold_minutes < 0):
        raise SystemExit("--threshold-minutes must be a finite non-negative number")
    with localcontext() as ctx:
        ctx.prec = len(args.threshold_minutes.as_tuple().digits) + 3
        ctx.Emin = MIN_EMIN
        ctx.Emax = MAX_EMAX
        threshold_seconds = args.threshold_minutes * 60
    latest_by_device: Dict[str, Tuple[datetime, str]] = {}
    records_total = 0
    records_evaluated = 0
    records_skipped = 0
    future_records = 0

    for record in iter_records(payload):
        records_total += 1
        device_id = get_key_path(record, args.device_key)
        last_seen_raw = get_key_path(record, args.timestamp_key)
        last_seen = observation_instant(last_seen_raw)
        usable_device_id = usable_identifier(device_id)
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
        age_seconds = elapsed_seconds(now, last_seen)
        if age_seconds >= threshold_seconds:
            offline_devices.append(
                {
                    "device_id": device_key,
                    "last_seen": render_instant(last_seen),
                    "minutes_since_seen": round(float(age_seconds / 60), 2),
                }
            )

    devices_evaluated = len(latest_by_device)
    coverage_status = (
        "unknown" if devices_evaluated == 0
        else "partial" if records_skipped
        else "complete"
    )
    result = {
        "evaluated_at": render_instant(now),
        "threshold_minutes": float(args.threshold_minutes),
        "threshold_minutes_exact": str(args.threshold_minutes),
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
        if args.property_key is not None and not args.property_key.strip():
            raise SystemExit("--property-key must be nonblank")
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
