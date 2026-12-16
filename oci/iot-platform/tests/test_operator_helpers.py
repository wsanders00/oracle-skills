#!/usr/bin/env python3
"""Offline behavior tests for the installed OCI IoT operator helpers.

All external commands used by the shell helpers are supplied from a temporary
directory placed first on PATH. The subprocess environment is allowlisted, so
local OCI profiles and credential variables cannot affect the tests.
"""

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_SKILL_ROOT = Path(__file__).resolve().parents[1]


def skill_root_from_args():
    if len(sys.argv) == 3 and sys.argv[1] == "--skill-root":
        root = Path(sys.argv.pop(2)).resolve()
        sys.argv.pop(1)
        return root
    return DEFAULT_SKILL_ROOT


SKILL_ROOT = skill_root_from_args()
DERIVE = SKILL_ROOT / "scripts" / "derive_domain_context.sh"
TWIN = SKILL_ROOT / "scripts" / "twin_tools.py"
PUBLISH = SKILL_ROOT / "templates" / "publish-curl.template.sh"


class OperatorHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="operator-helper-")
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls.jsonl"
        self._write_mock("oci", self._oci_mock())
        self._write_mock("jq", self._jq_mock())
        self._write_mock("curl", self._curl_mock())
        self._write_mock("date", self._date_mock())
        self._write_mock("cat", "#!/usr/bin/env python3\nimport sys\nsys.stdout.write(sys.stdin.read())\n")

    def tearDown(self):
        self.tmp.cleanup()

    def _write_mock(self, name, content):
        path = self.bin / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o700)

    def _oci_mock(self):
        calls = str(self.calls)
        return f'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
profile = args[args.index("--profile") + 1] if "--profile" in args else None
auth = args[args.index("--auth") + 1] if "--auth" in args else None
with open({calls!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"command": args[0] if args else "", "profile": bool(profile), "auth": auth or "default", "region": args[args.index("--region") + 1] if "--region" in args else None}}) + "\\n")
if os.environ.get("MOCK_OCI_FAIL") == "1":
    sys.exit(43)
if args and args[0] == "iot" and "domain" in args and "domain-group" not in args:
    print(json.dumps({{"data": {{"device-host": "device-host.device.iot.us-test-1.oci.oraclecloud.com", "iot-domain-group-id": "synthetic-group"}}}}))
elif args and "domain-group" in args:
    print(json.dumps({{"data": {{"data-host": "group-host.data.iot.us-test-1.oci.oraclecloud.com"}}}}))
else:
    sys.exit(91)
'''

    def _jq_mock(self):
        return '''#!/usr/bin/env python3
import json, sys
query = sys.argv[-1]
data = json.load(sys.stdin)
if query == '-r':
    query = sys.argv[-2]
parts = query.strip().lstrip('.').replace('"', '').split('.')
value = data
for part in parts:
    value = value.get(part) if isinstance(value, dict) else None
if value is None:
    print('null')
elif isinstance(value, (dict, list)):
    print(json.dumps(value))
else:
    print(value)
'''

    def _curl_mock(self):
        calls = str(self.calls)
        return f'''#!/usr/bin/env python3
import json, os, sys
if "--version" in sys.argv:
    print("curl " + os.environ.get("MOCK_CURL_VERSION", "8.7.1") + " synthetic")
    sys.exit(0)
with open({calls!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"command": "curl", "args": sys.argv[1:], "stdin": sys.stdin.read(), "status": int(os.environ.get("MOCK_CURL_HTTP_STATUS", "200")), "transport_fail": os.environ.get("MOCK_CURL_TRANSPORT_FAIL") == "1"}}) + "\\n")
if os.environ.get("MOCK_CURL_TRANSPORT_FAIL") == "1":
    sys.exit(7)
status = int(os.environ.get("MOCK_CURL_HTTP_STATUS", "200"))
if status >= 400 and "--fail-with-body" in sys.argv[1:]:
    print("synthetic HTTP error body")
    sys.exit(22)
print("mock publish accepted")
'''

    @staticmethod
    def _date_mock():
        return '''#!/usr/bin/env python3
print("2026-10-01T12:34:56")
'''

    def _env(self, extra=None):
        env = {
            "PATH": f"{self.bin}{os.pathsep}/usr/bin:/bin",
            "LC_ALL": "C",
            "LANG": "C",
            "TZ": "UTC",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
        if extra:
            env.update(extra)
        return env

    def _run(self, args, extra=None, input_text=None):
        return subprocess.run(
            args,
            cwd=self.root,
            env=self._env(extra),
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def _calls(self):
        if not self.calls.exists():
            return []
        return [json.loads(row) for row in self.calls.read_text().splitlines()]

    def _json_input(self, name, payload):
        path = self.root / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def _assert_condition(self, condition, label):
        if not condition:
            self.fail(label)

    def test_derive_default_auth_on_both_calls(self):
        result = self._run(["bash", str(DERIVE), "--iot-domain-id", "synthetic-domain"])
        calls = self._calls()
        self._assert_condition(result.returncode == 0, "derive_default_succeeds")
        self._assert_condition(len(calls) == 2, "derive_makes_two_reads")
        self._assert_condition(all(c["auth"] == "default" and not c["profile"] and c["region"] is None for c in calls), "derive_default_auth_consistent")
        self._assert_condition("REGION=us-test-1" in result.stdout and "DOMAIN_SHORT_ID=device-host" in result.stdout, "derive_metadata_extracted")

    def test_derive_region_on_both_calls_and_missing_values(self):
        result = self._run(["bash", str(DERIVE), "--region", "us-selected-1", "--iot-domain-id", "synthetic-domain"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c["region"] for c in self._calls()], ["us-selected-1"] * 2)
        self.calls.unlink()
        for tail in (["--region"], ["--region", ""], ["--region", "--auth"]):
            with self.subTest(tail=tail):
                result = self._run(["bash", str(DERIVE), *tail])
                self.assertEqual(result.returncode, 2)
                self.assertEqual(self._calls(), [])

    def test_iter_records_direct_envelopes_and_order(self):
        spec = importlib.util.spec_from_file_location("twin_tools", TWIN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        a, b = {"timestamp": "a", "value": 1}, {"value": 2}
        for payload, expected in (
            (a, [a]), ([a, b], [a, b]),
            ({"data": a}, [a]), ({"items": [a, b]}, [a, b]),
            ({"data": {"items": {"records": [a, b]}}}, [a, b]),
            ([{"data": [a]}, {"records": [b]}], [a, b]),
            ({"data": [], "items": [a], "records": [b]}, [a, b]),
            ({"value": 3, "data": "scalar"}, [{"value": 3, "data": "scalar"}]),
            ({"records": [b], "items": [a]}, [b, a]),
            ({"data": "scalar", "items": [a]}, [{"data": "scalar", "items": [a]}]),
            ({}, []), ([], []), ({"data": {}}, []),
            ({"items": []}, []), ({"records": []}, []),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(list(module.iter_records(payload)), expected)

    def test_iter_records_preserves_structured_field_collisions(self):
        spec = importlib.util.spec_from_file_location("twin_tools", TWIN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for key in ("data", "items", "records"):
            for value in ({"temperature": 23.5}, [{"temperature": 23.5}], {}, []):
                record = {"deviceId": "synthetic-device", "timestamp": "2026-10-01T00:00:00Z", key: value}
                for payload in (record, [record], {"data": {"items": [record]}}):
                    with self.subTest(key=key, value=value, payload=payload):
                        self.assertEqual(list(module.iter_records(payload)), [record])
        # Recognition does not depend on a particular device/timestamp schema.
        for key in ("data", "items", "records"):
            record = {"customIdentity": "synthetic", key: {"value": 1}}
            self.assertEqual(list(module.iter_records(record)), [record])

    def test_last_known_and_offline_preserve_structured_record_fields(self):
        for key in ("data", "items", "records"):
            record = {"deviceId": "synthetic-device", "timestamp": "2026-10-01T00:00:00Z", key: {"temperature": 23.5}}
            for payload in (record, {"records": [record]}):
                with self.subTest(key=key, payload=payload):
                    path = self._json_input("structured-record.json", payload)
                    result = self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                                        "--device-key", "deviceId", "--device-id", "synthetic-device"])
                    with self.subTest(command="last-known"):
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertEqual(json.loads(result.stdout)["record"], record)
                    result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                                        "--timestamp-key", "timestamp", "--threshold-minutes", "30",
                                        "--now", "2026-10-01T01:00:00Z"])
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    data = json.loads(result.stdout)
                    self.assertEqual(data["offline_count"], 1)
                    self.assertEqual(data["offline_devices"][0]["device_id"], "synthetic-device")

    def test_records_with_supported_paging_metadata(self):
        spec = importlib.util.spec_from_file_location("twin_tools", TWIN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        record = {"deviceId": "synthetic-device", "timestamp": "2026-10-01T00:00:00Z", "data": {"temperature": 23.5}}
        pages = [
            {"items": [record], "hasMore": False, "limit": 25, "offset": 0, "count": 1,
             "links": [{"rel": "self", "href": "https://synthetic.invalid/records"}]},
            {"data": [record], "opc-next-page": "synthetic-page"},
            {"data": {"items": [record], "hasMore": False}, "opc_next_page": None},
            {"records": [record], "count": 1},
        ]
        for page in pages:
            with self.subTest(page=page, command="iteration"):
                self.assertEqual(list(module.iter_records(page)), [record])
            path = self._json_input("paged-records.json", page)
            result = self._run([sys.executable, str(TWIN), "last-known", "--input", path])
            with self.subTest(page=page, command="last-known"):
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["record"], record)
            result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                                "--timestamp-key", "timestamp", "--threshold-minutes", "30",
                                "--now", "2026-10-01T01:00:00Z"])
            with self.subTest(page=page, command="offline"):
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["offline_count"], 1)
        for page in ({"items": [], "hasMore": False, "count": 0, "links": []},
                     {"data": [], "opc-next-page": None}):
            self.assertEqual(list(module.iter_records(page)), [])
        for record in ({"items": [record], "hasMore": "application-value"},
                       {"records": [], "count": True},
                       {"data": {}, "etag": {"application": "value"}},
                       {"data": {}, "etag": "revision", "deviceId": "sensor-1"},
                       {"data": {}, "opc-next-page": {"application": "value"}}):
            self.assertEqual(list(module.iter_records(record)), [record])

    def test_derive_metadata_with_actual_jq_when_available(self):
        jq_path = shutil.which("jq")
        if jq_path is None:
            self.skipTest("jq executable unavailable")
        mock_jq = self.bin / "jq"
        hidden_mock = self.root / "jq.mock"
        mock_jq.rename(hidden_mock)
        try:
            env = {"PATH": f"{self.bin}{os.pathsep}{Path(jq_path).parent}{os.pathsep}/usr/bin:/bin"}
            result = self._run(["bash", str(DERIVE), "--iot-domain-id", "synthetic-domain"], env)
        finally:
            hidden_mock.rename(mock_jq)
        calls = self._calls()
        self._assert_condition(result.returncode == 0 and len(calls) == 2, "derive_actual_jq_succeeds")
        self._assert_condition("REGION=us-test-1" in result.stdout and "DOMAIN_SHORT_ID=device-host" in result.stdout, "derive_actual_jq_extracts_metadata")

    def test_derive_named_profile_on_both_calls(self):
        result = self._run(["bash", str(DERIVE), "--profile", "named", "--iot-domain-id", "synthetic-domain"])
        calls = self._calls()
        self._assert_condition(result.returncode == 0 and len(calls) == 2, "derive_named_succeeds")
        self._assert_condition(all(c["profile"] and c["auth"] == "default" for c in calls), "derive_named_profile_consistent")

    def test_derive_security_token_profile_consistent(self):
        result = self._run(["bash", str(DERIVE), "--profile", "named", "--auth", "security_token", "--iot-domain-id", "synthetic-domain"])
        calls = self._calls()
        self._assert_condition(result.returncode == 0 and len(calls) == 2, "derive_token_succeeds")
        self._assert_condition(all(c["profile"] and c["auth"] == "security_token" for c in calls), "derive_token_auth_consistent")

    def test_derive_workload_auth_without_profile(self):
        result = self._run(["bash", str(DERIVE), "--auth", "oke_workload_identity", "--iot-domain-id", "synthetic-domain"])
        calls = self._calls()
        self._assert_condition(result.returncode == 0 and len(calls) == 2, "derive_workload_succeeds")
        self._assert_condition(all(not c["profile"] and c["auth"] == "oke_workload_identity" for c in calls), "derive_workload_auth_consistent")

    def test_derive_missing_domain_fails_before_oci(self):
        result = self._run(["bash", str(DERIVE)])
        self._assert_condition(result.returncode != 0 and not self._calls(), "derive_requires_domain")

    def test_derive_oci_failure_propagates(self):
        result = self._run(["bash", str(DERIVE), "--iot-domain-id", "synthetic-domain"], {"MOCK_OCI_FAIL": "1"})
        self._assert_condition(result.returncode == 43 and len(self._calls()) == 1, "derive_oci_failure_propagates")

    def test_derive_missing_option_value_is_usage_error(self):
        result = self._run(["bash", str(DERIVE), "--auth"])
        self._assert_condition(result.returncode == 2 and not self._calls(), "derive_missing_value_usage_error")

    def test_derive_missing_required_metadata_fails(self):
        original = (self.bin / "oci").read_text(encoding="utf-8")
        mock = self.bin / "oci"
        cases = (
            (original.replace('"device-host": "device-host.device.iot.us-test-1.oci.oraclecloud.com", ', ""), "device_host"),
            (original.replace(', "iot-domain-group-id": "synthetic-group"', ""), "domain_group_id"),
            (original.replace('"data-host": "group-host.data.iot.us-test-1.oci.oraclecloud.com"', ""), "data_host"),
        )
        for source, label in cases:
            with self.subTest(case=f"derive_missing_{label}"):
                mock.write_text(source, encoding="utf-8")
                result = self._run(["bash", str(DERIVE), "--iot-domain-id", "synthetic-domain"])
                self._assert_condition(result.returncode != 0, f"derive_missing_{label}_fails")

    def test_last_known_wrapped_records_dot_paths_offsets_and_filter(self):
        path = self._json_input("wrapped.json", {"data": [
            {"device": {"id": "a"}, "observed": {"at": "2026-10-01T08:00:00-04:00"}, "reading": {"value": 1}},
            {"device": {"id": "b"}, "observed": {"at": "2026-10-01T14:30:00+02:00"}, "reading": {"value": 7}},
            {"device": {"id": "a"}, "observed": {"at": "2026-10-01T13:00:00Z"}, "reading": {"value": 2}},
        ]})
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", path, "--device-key", "device.id", "--device-id", "a", "--timestamp-key", "observed.at", "--value-key", "reading.value"])
        data = json.loads(result.stdout)
        self._assert_condition(result.returncode == 0, "last_known_succeeds")
        self._assert_condition(data["record"]["device"]["id"] == "a" and data["selected_value"] == 2, "last_known_filters_and_uses_dot_path")
        self._assert_condition(data["latest_timestamp"] == "2026-10-01T13:00:00+00:00", "last_known_normalizes_offsets")

    def test_last_known_list_of_wrapped_records(self):
        path = self._json_input("list.json", [{"data": [{"timestamp": "2026-10-01T00:00:00Z", "value": 1}]}, {"timestamp": "2026-10-01T01:00:00Z", "value": 2}])
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", path])
        self._assert_condition(result.returncode == 0 and json.loads(result.stdout)["record"]["value"] == 2, "last_known_list_records")

    def _property_reading(self, records, *options):
        path = self._json_input("property-readings.json", records)
        return self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                          "--timestamp-key", "sample.observedAt", "--property-key",
                          "sample.temperatureC", *options])

    def test_property_selection_precedes_ranking_and_preserves_falsey_values(self):
        for value in (0, False, ""):
            wanted = {"deviceId": "a", "sample": {
                "temperatureC": value, "observedAt": "2026-10-01T12:00:00.123456700Z"}}
            others = [
                {"deviceId": "a", "sample": {"observedAt": "2026-10-01T12:00:00.123456789Z"}},
                {"deviceId": "a", "sample": {"temperatureC": None, "observedAt": "2026-10-02T00:00:00Z"}},
                {"deviceId": "b", "sample": {"temperatureC": 99, "observedAt": "2026-10-03T00:00:00Z"}},
            ]
            for records in ([wanted, *others], [*reversed(others), wanted]):
                with self.subTest(value=value, records=records):
                    result = self._property_reading(records, "--device-key", "deviceId", "--device-id", "a")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIs(type(json.loads(result.stdout)["selected_value"]), type(value))
                    self.assertEqual(json.loads(result.stdout), {
                        "selected_value": value, "record": wanted,
                        "latest_timestamp": "2026-10-01T12:00:00.1234567+00:00",
                    })

    def test_property_absent_or_null_is_no_reading(self):
        for records in ([], [{"sample": {"temperatureC": None}}],
                        [{"sample": {"observedAt": "2026-10-01T12:00:00Z"}}],
                        [{"_metadata": {"timeLastHeard": "2026-10-02T00:00:00Z"}}],
                        [{"etag": "only-etag"}]):
            with self.subTest(records=records):
                result = self._property_reading(records)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("selected_value", json.loads(result.stdout))

    def test_property_unknown_ordering_does_not_claim_an_overall_winner(self):
        dated = {"sample": {"temperatureC": 7, "observedAt": "2026-10-01T12:00:00Z"}}
        for unknown_time in (None, "invalid", ""):
            undated = {"sample": {"temperatureC": 0}}
            if unknown_time is not None:
                undated["sample"]["observedAt"] = unknown_time
            for records in ([undated], [dated, undated], [undated, dated],
                            [undated, {"sample": {"temperatureC": False}}]):
                with self.subTest(records=records):
                    result = self._property_reading(records)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    data = json.loads(result.stdout)
                    self.assertFalse(data["latest_overall_known"])
                    self.assertEqual(data["ordering"], {
                        "status": "incomplete", "eligible_records": len(records),
                        "undated_records": len(records) - (dated in records),
                    })
                    if len(records) == 1:
                        self.assertEqual(data["selected_value"], 0)
                        self.assertEqual(data["record"], undated)
                        self.assertIsNone(data["latest_timestamp"])
                    elif dated in records:
                        self.assertEqual(data["latest_dated"], {
                            "selected_value": 7, "record": dated,
                            "latest_timestamp": "2026-10-01T12:00:00+00:00",
                        })
                        self.assertNotIn("record", data)
                        self.assertNotIn("selected_value", data)
                    else:
                        self.assertNotIn("record", data)
                        self.assertNotIn("latest_dated", data)
                        self.assertIn("no winner", data["error"])

    def test_property_option_is_exclusive_and_highlight_still_ranks_all_records(self):
        path = self._json_input("highlight.json", [
            {"timestamp": "2026-10-01T12:00:00Z", "value": 0},
            {"timestamp": "2026-10-01T13:00:00Z"},
        ])
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                            "--value-key", "value"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)["selected_value"])
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                            "--value-key", "value", "--property-key", "value"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("not allowed", result.stderr)

    def test_exact_device_filter_rejects_nonidentifiers_and_preserves_numeric_ids(self):
        invalid = [{"sample": {"temperatureC": 9, "observedAt": "2026-10-02T00:00:00Z"}}]
        invalid += [{"deviceId": value, "sample": {
            "temperatureC": 9, "observedAt": "2026-10-02T00:00:00Z"}}
            for value in (None, True, False, {}, [], " ")]
        for identifier in ("None", 7, 7.5, 0):
            wanted = {"deviceId": identifier, "sample": {
                "temperatureC": 0, "observedAt": "2026-10-01T12:00:00Z"}}
            for records in ([wanted, *invalid], [*invalid, wanted]):
                with self.subTest(identifier=identifier, records=records):
                    result = self._property_reading(records, "--device-key", "deviceId",
                                                    "--device-id", str(identifier))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["record"], wanted)
        result = self._property_reading(invalid, "--device-key", "deviceId", "--device-id", "None")
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_mixed_whole_second_and_nanosecond_timestamps(self):
        older = {"timestamp": "2026-10-01T12:00:00Z", "value": 1}
        for timestamp in ("2026-10-01T12:00:00.000000100Z",
                          "20261001T130000,000000100+010000",
                          "2026-10-01T13:00:00.000000200+01:00:00.000000100"):
            newer = {"timestamp": timestamp, "value": 2}
            for records in ([older, newer], [newer, older]):
                with self.subTest(timestamp=timestamp, records=records):
                    path = self._json_input("mixed-precision.json", records)
                    result = self._run([sys.executable, str(TWIN), "last-known", "--input", path])
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {
                        "record": newer, "latest_timestamp": "2026-10-01T12:00:00.0000001+00:00"})

    def test_timestamp_normalization_rejects_mixed_separators(self):
        for timestamp in ("2026-1001T12:00:00Z", "202610-01T12:00:00Z",
                          "2026-10-01T12:0000Z", "2026-10-01T1200:00Z",
                          "2026-10-01T12:00:00+01:0000", "2026-10-01T12:00:00+0100:00"):
            with self.subTest(timestamp=timestamp):
                result = self._property_reading([{
                    "sample": {"temperatureC": 0, "observedAt": timestamp}}])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIsNone(json.loads(result.stdout)["latest_timestamp"])

    def test_blank_property_path_fails_before_input_read(self):
        for key in ("", "  "):
            with self.subTest(key=key):
                result = self._run([sys.executable, str(TWIN), "last-known", "--input",
                                    str(self.root / "absent.json"), "--property-key", key])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--property-key must be nonblank", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_offline_submicrosecond_future_keeps_older_history(self):
        older = {"deviceId": "a", "lastSeen": "2026-10-01T11:00:00Z"}
        future = {"deviceId": "a", "lastSeen": "2026-10-01T12:00:00.0000001Z"}
        for records in ([older, future], [future, older]):
            with self.subTest(records=records):
                path = self._json_input("future-nanoseconds.json", records)
                result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                                    "--threshold-minutes", "30", "--now", "2026-10-01T12:00:00Z"])
                self.assertEqual(result.returncode, 2, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data["coverage"], {
                    "scope": "recognized_records", "status": "partial", "records_total": 2,
                    "records_evaluated": 1, "records_skipped": 1, "future_records": 1,
                    "devices_evaluated": 1,
                })
                self.assertEqual(data["offline_devices"], [{"device_id": "a",
                    "last_seen": "2026-10-01T11:00:00+00:00", "minutes_since_seen": 60.0}])

    def test_offline_exact_reference_threshold_and_latest_selection(self):
        records = [
            {"deviceId": "boundary", "lastSeen": "2026-10-01T11:30:00.0000001Z"},
            {"deviceId": "older", "lastSeen": "2026-10-01T11:30:00Z"},
            {"deviceId": "newer", "lastSeen": "2026-10-01T11:30:00.0000002Z"},
            {"deviceId": "reference", "lastSeen": "2026-10-01T12:00:00.0000001Z"},
            {"deviceId": "latest", "lastSeen": "2026-10-01T11:30:00Z"},
            {"deviceId": "latest", "lastSeen": "2026-10-01T11:30:00.0000002Z"},
        ]
        for ordered in (records, list(reversed(records))):
            path = self._json_input("exact-threshold.json", ordered)
            result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                                "--threshold-minutes", "30", "--now", "2026-10-01T13:00:00.0000002+01:00:00.0000001"])
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["evaluated_at"], "2026-10-01T12:00:00.0000001+00:00")
            self.assertEqual({row["device_id"] for row in data["offline_devices"]}, {"boundary", "older"})
            self.assertEqual(data["coverage"]["future_records"], 0)

    def test_offline_threshold_retains_decimal_input_precision(self):
        path = self._json_input("decimal-threshold.json", [
            {"deviceId": "a", "lastSeen": "2026-10-01T11:30:00Z"}])
        for threshold, expected in (("29.9999999999999999999999999999", 1),
                                    ("30", 1), ("30.0000000000000000000000000001", 0)):
            with self.subTest(threshold=threshold):
                result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                                    "--threshold-minutes", threshold, "--now", "2026-10-01T12:00:00Z"])
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data["offline_count"], expected)
                self.assertEqual(data["threshold_minutes_exact"], threshold)

    def test_last_known_orders_full_fraction_and_retains_first_equal_instant(self):
        earlier = {"timestamp": "2026-10-01T13:00:00.123456700Z", "value": 17}
        later = {"timestamp": "2026-10-01T14:00:00.123456789+01:00", "value": 23}
        equal = {"timestamp": "2026-10-01T13:00:00.1234567890Z", "value": 42}
        # The positive offset borrows a second across midnight; the negative
        # offset below expresses exactly the same instant.
        midnight = {"timestamp": "2026-10-02T00:00:01.0000001+00:00:01.0000009", "value": 1}
        same = {"timestamp": "2026-10-01T23:59:59.9999991-00:00:00.0000001", "value": 2}
        after = {"timestamp": "2026-10-01T23:59:59.9999993Z", "value": 3}
        expected_utc = "2026-10-01T13:00:00.123456789+00:00"
        for records, winner, timestamp in (
            ([earlier, later], later, expected_utc), ([later, earlier], later, expected_utc),
            ([later, equal], later, expected_utc), ([equal, later], equal, expected_utc),
            ([midnight, same], midnight, "2026-10-01T23:59:59.9999992+00:00"),
            ([same, midnight], same, "2026-10-01T23:59:59.9999992+00:00"),
            ([midnight, after], after, "2026-10-01T23:59:59.9999993+00:00"),
        ):
            with self.subTest(records=records):
                path = self._json_input("observations.json", records)
                result = self._run([sys.executable, str(TWIN), "last-known", "--input", path])
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output["record"], winner)
                self.assertEqual(output["latest_timestamp"], timestamp)

    def test_last_known_unwrapped_records_with_nested_timestamps(self):
        path = self._json_input("unwrapped-nested.json", [
            {"deviceId": "a", "_metadata": {"timeLastHeard": "2026-10-01T10:00:00Z"}},
            {"deviceId": "b", "_metadata": {"timeLastHeard": "2026-10-01T11:00:00Z"}},
            {"deviceId": "a", "_metadata": {"timeLastHeard": "2026-10-01T12:00:00Z"}},
        ])
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", path, "--device-key", "deviceId", "--device-id", "a", "--timestamp-key", "_metadata.timeLastHeard"])
        data = json.loads(result.stdout)
        self._assert_condition(result.returncode == 0 and data["record"]["deviceId"] == "a", "last_known_unwrapped_records_filter")
        self._assert_condition(data["latest_timestamp"] == "2026-10-01T12:00:00+00:00", "last_known_unwrapped_records_nested_timestamp")

    def test_last_known_oci_object_wrapper_with_metadata_timestamp(self):
        record = {"deviceId": "synthetic-device",
                  "_metadata": {"timeLastHeard": "2026-10-01T12:34:56Z"}}
        for metadata in ({}, {"etag": "sample-tag"}):
            with self.subTest(metadata=metadata):
                path = self._json_input("oci-object-wrapper.json", {"data": record, **metadata})
                result = self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                                    "--device-key", "deviceId", "--device-id", "synthetic-device",
                                    "--timestamp-key", "_metadata.timeLastHeard"])
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data["record"], record)
                self.assertEqual(data["latest_timestamp"], "2026-10-01T12:34:56+00:00")

    def test_last_known_no_timestamp_is_nonzero(self):
        path = self._json_input("empty.json", {"data": [{"timestamp": "invalid"}]})
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", path])
        self._assert_condition(result.returncode == 1, "last_known_rejects_unparseable")

    def test_last_known_malformed_json_is_clean_error(self):
        path = self.root / "malformed.json"
        path.write_text("{", encoding="utf-8")
        result = self._run([sys.executable, str(TWIN), "last-known", "--input", str(path)])
        self._assert_condition(result.returncode != 0, "last_known_malformed_json_nonzero")

    def test_offline_threshold_includes_equal_boundary_and_uses_latest(self):
        path = self._json_input("offline.json", {"items": [
            {"deviceId": "boundary", "lastSeen": "2026-10-01T09:30:00-01:00"},
            {"deviceId": "boundary", "lastSeen": "2026-10-01T11:30:00Z"},
            {"deviceId": "online", "lastSeen": "2026-10-01T11:31:00Z"},
        ]})
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path, "--threshold-minutes", "30", "--now", "2026-10-01T12:00:00Z"])
        data = json.loads(result.stdout)
        self._assert_condition(result.returncode == 0, "offline_succeeds")
        self._assert_condition(data["offline_count"] == 1 and data["offline_devices"][0]["device_id"] == "boundary", "offline_threshold_boundary_and_latest")
        self.assertEqual(data["coverage"], {
            "scope": "recognized_records", "status": "complete", "records_total": 3,
            "records_evaluated": 3, "records_skipped": 0, "future_records": 0,
            "devices_evaluated": 2,
        })

    def test_offline_threshold_above_boundary_keeps_device_online(self):
        path = self._json_input("offline-boundary.json", [{"deviceId": "d", "lastSeen": "2026-10-01T11:30:00Z"}])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path, "--threshold-minutes", "30.01", "--now", "2026-10-01T12:00:00Z"])
        self._assert_condition(result.returncode == 0 and json.loads(result.stdout)["offline_count"] == 0, "offline_above_boundary_online")

    def test_offline_invalid_now_fails(self):
        path = self._json_input("offline-invalid-now.json", [])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path, "--threshold-minutes", "30", "--now", "bad"])
        self._assert_condition(result.returncode != 0, "offline_invalid_now_fails")

    def test_offline_invalid_threshold_fails(self):
        path = self._json_input("offline-invalid-threshold.json", [])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path, "--threshold-minutes", "NaN", "--now", "2026-10-01T12:00:00Z"])
        self._assert_condition(result.returncode != 0, "offline_nonfinite_threshold_fails")

    def test_offline_negative_threshold_fails(self):
        path = self._json_input("offline-negative-threshold.json", [])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path, "--threshold-minutes", "-1", "--now", "2026-10-01T12:00:00Z"])
        self._assert_condition(result.returncode != 0, "offline_negative_threshold_fails")

    def test_offline_infinite_threshold_fails(self):
        path = self._json_input("offline-infinite-threshold.json", [])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path, "--threshold-minutes", "inf", "--now", "2026-10-01T12:00:00Z"])
        self._assert_condition(result.returncode != 0, "offline_infinite_threshold_fails")

    def test_offline_coverage_scope_and_statuses(self):
        valid = {"deviceId": "healthy", "lastSeen": "2026-10-01T12:00:00Z"}
        cases = (
            ([valid], 0, "complete", 1, 1, 0, 0, 1),
            ([{"deviceId": "missing-time"}], 2, "unknown", 1, 0, 1, 0, 0),
            ([{"deviceId": "bad-time", "lastSeen": "bad"}], 2, "unknown", 1, 0, 1, 0, 0),
            ([], 2, "unknown", 0, 0, 0, 0, 0),
            ([valid, {"deviceId": "bad-time", "lastSeen": "bad"}], 2, "partial", 2, 1, 1, 0, 1),
            ([{"deviceId": "future", "lastSeen": "2026-10-01T12:00:01Z"}], 2, "unknown", 1, 0, 1, 1, 0),
            ([valid, {"deviceId": "healthy", "lastSeen": "2026-10-01T12:00:01Z"}], 2, "partial", 2, 1, 1, 1, 1),
            ([{"deviceId": True, "lastSeen": "2026-10-01T12:00:01Z"}], 2, "unknown", 1, 0, 1, 1, 0),
            ([valid, valid], 0, "complete", 2, 2, 0, 0, 1),
            ([{"deviceId": value, "lastSeen": "2026-10-01T12:00:00Z"}
              for value in (None, True, [], {}, " ")],
             2, "unknown", 5, 0, 5, 0, 0),
            ([{"deviceId": 7, "lastSeen": "2026-10-01T12:00:00Z"}], 0, "complete", 1, 1, 0, 0, 1),
            ([{"deviceId": "edge", "lastSeen": "0001-01-01T00:00:00+23:59"}], 2, "unknown", 1, 0, 1, 0, 0),
        )
        for index, (records, exit_code, status, total, evaluated, skipped, future, devices) in enumerate(cases):
            with self.subTest(index=index):
                path = self._json_input(f"offline-coverage-{index}.json", records)
                result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                                    "--threshold-minutes", "30", "--now", "2026-10-01T12:00:00Z"])
                self.assertEqual(result.returncode, exit_code, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data["coverage"], {
                    "scope": "recognized_records", "status": status,
                    "records_total": total, "records_evaluated": evaluated,
                    "records_skipped": skipped, "future_records": future,
                    "devices_evaluated": devices,
                })

    def test_offline_ignored_entries_are_outside_recognized_scope(self):
        path = self._json_input("offline-ignored.json", [
            {"deviceId": "valid", "lastSeen": "2026-10-01T12:00:00Z"}, {}, None, "invalid", 42,
        ])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                            "--threshold-minutes", "30", "--now", "2026-10-01T12:00:00Z"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["coverage"], {
            "scope": "recognized_records", "status": "complete", "records_total": 1,
            "records_evaluated": 1, "records_skipped": 0, "future_records": 0,
            "devices_evaluated": 1,
        })

    def test_offline_only_ignored_entries_have_unknown_coverage(self):
        path = self._json_input("offline-only-ignored.json", [{}, None, "invalid", 42])
        result = self._run([sys.executable, str(TWIN), "offline", "--input", path,
                            "--threshold-minutes", "30", "--now", "2026-10-01T12:00:00Z"])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)["coverage"]["status"], "unknown")

    def test_telemetry_metric_parsing_and_output_file(self):
        out = self.root / "telemetry.json"
        result = self._run([sys.executable, str(TWIN), "telemetry-template", "--device-id", "synthetic-device", "--twin-id", "synthetic-twin", "--metric", "integer=7", "--metric", "decimal=2.5", "--metric", "label=warm", "--metric", "exponent=1e3", "--metric", "decimal_exponent=1.0e3", "--metric", "negative_exponent=2e-3", "--output", str(out)])
        data = strict_json(out.read_text(encoding="utf-8"))
        self._assert_condition(result.returncode == 0 and data["metrics"] == {
            "integer": 7, "decimal": 2.5, "label": "warm", "exponent": 1000.0,
            "decimal_exponent": 1000.0, "negative_exponent": 0.002,
        }, "telemetry_parses_metric_types")
        self._assert_condition(data["deviceId"] == "synthetic-device" and data["digitalTwinId"] == "synthetic-twin", "telemetry_required_identifiers")
        self._assert_condition(parse_utc(data["observedAt"]) is not None, "telemetry_timestamp_is_utc")

    def test_telemetry_output_stdout(self):
        result = self._run([sys.executable, str(TWIN), "telemetry-template", "--device-id", "synthetic-device", "--twin-id", "synthetic-twin"])
        self._assert_condition(result.returncode == 0 and isinstance(json.loads(result.stdout), dict), "telemetry_writes_json_to_stdout")

    def test_telemetry_malformed_metric_fails(self):
        result = self._run([sys.executable, str(TWIN), "telemetry-template", "--device-id", "synthetic-device", "--twin-id", "synthetic-twin", "--metric", "missing-separator"])
        self._assert_condition(result.returncode != 0, "telemetry_malformed_metric_fails")

    def test_telemetry_rejects_nonfinite_without_writing_output(self):
        for index, metric in enumerate(("overflow=1e999", "temperature=1.0e309", "nan=NaN", "infinity=Infinity", "negative_infinity=-inf")):
            with self.subTest(metric=metric):
                out = self.root / f"invalid-telemetry-{index}.json"
                out.write_text("preserve this", encoding="utf-8")
                result = self._run([sys.executable, str(TWIN), "telemetry-template", "--device-id", "d",
                                    "--twin-id", "t", "--metric", metric, "--output", str(out)])
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(out.read_text(encoding="utf-8"), "preserve this")
        absent = self.root / "absent-telemetry.json"
        result = self._run([sys.executable, str(TWIN), "telemetry-template", "--device-id", "d",
                            "--twin-id", "t", "--metric", "bad=1e999", "--output", str(absent)])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertFalse(absent.exists())

    def test_telemetry_stdout_is_strict_json(self):
        result = self._run([sys.executable, str(TWIN), "telemetry-template", "--device-id", "d", "--twin-id", "t",
                            "--metric", "integer=9007199254740993", "--metric", "label=plain text"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(strict_json(result.stdout)["metrics"], {"integer": 9007199254740993, "label": "plain text"})

    def test_publish_default_reference_path_and_required_values(self):
        env = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        result = self._run(["bash", str(PUBLISH)], env)
        calls = self._calls()
        call = next((item for item in calls if item["command"] == "curl"), {})
        args = call.get("args", [])
        self._assert_condition(result.returncode == 0 and call != {}, "publish_default_succeeds")
        self._assert_condition(args[-1].endswith("/sampletopic"), "publish_default_reference_path")
        self._assert_condition(call.get("stdin") == "Authorization: Basic " + base64.b64encode(b"synthetic-user:synthetic-secret").decode() + "\n", "publish_basic_auth_supplied")

    def test_publish_stdin_auth_and_no_trace_or_redirects(self):
        values = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        result = self._run(["bash", "-x", str(PUBLISH)], values)
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self._calls()[0]["args"]
        self.assertEqual(args[0], "-q")
        self.assertIn("@-", args)
        for flag in ("-u", "--user", "-L", "--location", "--trace", "--verbose"):
            self.assertNotIn(flag, args)
        diagnostics = result.stdout + result.stderr + json.dumps(args)
        for secret in (values["DEVICE_USER"], values["DEVICE_SECRET"], base64.b64encode(b"synthetic-user:synthetic-secret").decode()):
            self.assertNotIn(secret, diagnostics)

    def test_publish_unsupported_curl_stops_before_publish(self):
        values = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        for version in ("7.75.0", "6.99.0", "unknown"):
            with self.subTest(version=version):
                result = self._run(["bash", str(PUBLISH)], {**values, "MOCK_CURL_VERSION": version})
                self.assertEqual(result.returncode, 2)
                self.assertEqual(self._calls(), [])

    def test_publish_reference_path_gets_one_leading_slash(self):
        env = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1", "REFERENCE_ENDPOINT": "nested/sample"}
        result = self._run(["bash", str(PUBLISH)], env)
        call = next((item for item in self._calls() if item["command"] == "curl"), {})
        args = call.get("args", [])
        self._assert_condition(result.returncode == 0 and args[-1].endswith("/nested/sample"), "publish_reference_path_constructed")

    def test_publish_multiple_leading_slashes_are_normalized(self):
        env = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1", "REFERENCE_ENDPOINT": "///nested/sample"}
        result = self._run(["bash", str(PUBLISH)], env)
        call = next((item for item in self._calls() if item["command"] == "curl"), {})
        args = call.get("args", [])
        self._assert_condition(result.returncode == 0 and args[-1].endswith("/nested/sample"), "publish_multiple_slashes_normalized")

    def test_publish_malformed_reference_fails_before_curl(self):
        values = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        for endpoint, label in (("https://other.invalid/path", "scheme"), ("/bad path", "whitespace")):
            with self.subTest(case=f"publish_malformed_{label}"):
                result = self._run(["bash", str(PUBLISH)], {**values, "REFERENCE_ENDPOINT": endpoint})
                self._assert_condition(result.returncode == 2 and not self._calls(), f"publish_malformed_{label}_rejected")

    def test_publish_empty_reference_uses_default_path(self):
        env = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1", "REFERENCE_ENDPOINT": ""}
        result = self._run(["bash", str(PUBLISH)], env)
        call = next((item for item in self._calls() if item["command"] == "curl"), {})
        self._assert_condition(result.returncode == 0 and call.get("args", [])[-1].endswith("/sampletopic"), "publish_empty_reference_uses_default")

    def test_publish_each_required_value_fails_before_curl(self):
        values = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        for missing in tuple(values):
            with self.subTest(case=f"publish_missing_{missing.lower()}"):
                env = {key: value for key, value in values.items() if key != missing}
                result = self._run(["bash", str(PUBLISH)], env)
                self._assert_condition(result.returncode != 0 and not any(c["command"] == "curl" for c in self._calls()), "publish_missing_required_rejected")
        for empty in tuple(values):
            with self.subTest(case=f"publish_empty_{empty.lower()}"):
                env = {**values, empty: ""}
                result = self._run(["bash", str(PUBLISH)], env)
                self._assert_condition(result.returncode != 0 and not any(c["command"] == "curl" for c in self._calls()), "publish_empty_required_rejected")

    def test_publish_curl_failure_propagates(self):
        env = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1", "MOCK_CURL_TRANSPORT_FAIL": "1"}
        result = self._run(["bash", str(PUBLISH)], env)
        self._assert_condition(result.returncode == 7, "publish_transport_failure_propagates")

    def test_publish_http_status_uses_curl_fail_semantics(self):
        values = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        for status, expected, label in (("200", 0, "success"), ("401", 22, "unauthorized")):
            with self.subTest(case=f"publish_http_{label}"):
                result = self._run(["bash", str(PUBLISH)], {**values, "MOCK_CURL_HTTP_STATUS": status})
                call = next((item for item in reversed(self._calls()) if item["command"] == "curl"), {})
                self._assert_condition(result.returncode == expected, f"publish_http_{label}_exit")
                self._assert_condition("--fail-with-body" in call.get("args", []), f"publish_http_{label}_curl_fail_flag")
                args = call["args"]
                sample = json.loads(args[args.index("-d") + 1])
                self.assertEqual(result.stderr.strip(), f"Attempted sample time: {sample['time']}")
                if int(status) >= 400:
                    self.assertIn("synthetic HTTP error body", result.stdout)

    def test_synthetic_csr_requests_selected_extensions(self):
        openssl = shutil.which("openssl")
        self.assertIsNotNone(openssl, "OpenSSL is required for the offline CSR check")
        doc = (SKILL_ROOT / "references" / "cli-workflows.md").read_text()
        section = doc.split("<!-- CSR-SYNTHETIC -->", 1)[1].split("<!-- /CSR-SYNTHETIC -->", 1)[0]
        script = section.split("```bash\n", 1)[1].split("```", 1)[0]
        # Use the selected executable, not the shell helper's isolated mock PATH.
        env = {"PATH": str(Path(openssl).parent) + ":/usr/bin:/bin", "LC_ALL": "C"}
        result = subprocess.run(["bash", "-e", "-c", script], cwd=self.root, env=env,
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Requested Extensions:", result.stdout)
        self.assertIn("CA:FALSE", result.stdout)
        self.assertIn("synthetic-device.invalid", result.stdout)
        # A section can have another name: it selects the same extension content.
        renamed = script.replace("v3_req", "selected_extensions")
        result = subprocess.run(["bash", "-e", "-c", renamed], cwd=self.root, env=env,
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CA:FALSE", result.stdout)

    def test_last_known_requires_complete_nonblank_filter_pair_before_read(self):
        missing_file = str(self.root / "does-not-exist.json")
        cases = (
            (["--device-key", "deviceId"], "missing_id"),
            (["--device-id", "device-a"], "missing_key"),
            (["--device-key", "", "--device-id", "device-a"], "blank_key"),
            (["--device-key", "   ", "--device-id", "device-a"], "whitespace_key"),
            (["--device-key", "deviceId", "--device-id", ""], "empty_id"),
            (["--device-key", "deviceId", "--device-id", "   "], "blank_id"),
        )
        for options, label in cases:
            with self.subTest(case=label):
                result = self._run([sys.executable, str(TWIN), "last-known", "--input", missing_file, *options])
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("--device-key and --device-id", result.stderr)

    def test_last_known_complete_pair_filters_exactly_and_unfiltered_still_works(self):
        path = self._json_input("filter-pair.json", [
            {"device": {"id": "a"}, "timestamp": "2026-10-01T10:00:00Z"},
            {"device": {"id": "b"}, "timestamp": "2026-10-01T12:00:00Z"},
        ])
        selected = self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                              "--device-key", "device.id", "--device-id", "a"])
        self.assertEqual(selected.returncode, 0, selected.stderr)
        self.assertEqual(json.loads(selected.stdout)["record"]["device"]["id"], "a")
        unfiltered = self._run([sys.executable, str(TWIN), "last-known", "--input", path])
        self.assertEqual(unfiltered.returncode, 0, unfiltered.stderr)
        self.assertEqual(json.loads(unfiltered.stdout)["record"]["device"]["id"], "b")
        missing_nested = self._run([sys.executable, str(TWIN), "last-known", "--input", path,
                                    "--device-key", "missing.id", "--device-id", "a"])
        self.assertEqual(missing_nested.returncode, 1)
        self.assertIn("No record matched", missing_nested.stdout)

    def test_publish_host_fields_are_ascii_dns_labels_and_reject_injection_before_curl(self):
        base = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        cases = (("DOMAIN_SHORT_ID", "-bad", "domain_leading_hyphen"),
                 ("DOMAIN_SHORT_ID", "bad.", "domain_dot"),
                 ("DOMAIN_SHORT_ID", "bad/path", "domain_slash"),
                 ("DOMAIN_SHORT_ID", "bad\\host", "domain_backslash"),
                 ("DOMAIN_SHORT_ID", "bad%2ehost", "domain_percent"),
                 ("DOMAIN_SHORT_ID", "bad@host", "domain_at"),
                 ("DOMAIN_SHORT_ID", "bad?host", "domain_query"),
                 ("DOMAIN_SHORT_ID", "bad#host", "domain_fragment"),
                 ("DOMAIN_SHORT_ID", "bad:443", "domain_port"),
                 ("DOMAIN_SHORT_ID", "bad host", "domain_whitespace"),
                 ("DOMAIN_SHORT_ID", "bad\nhost", "domain_control"),
                 ("DOMAIN_SHORT_ID", "bad-", "domain_trailing_hyphen"),
                 ("DOMAIN_SHORT_ID", "é", "domain_nonascii"),
                 ("OCI_REGION", "bad_region", "region_underscore"),
                 ("OCI_REGION", "a" * 64, "region_too_long"))
        for key, value, label in cases:
            with self.subTest(case=label):
                result = self._run(["bash", str(PUBLISH)], {**base, key: value})
                self.assertEqual(result.returncode, 2)
                self.assertFalse(any(c["command"] == "curl" for c in self._calls()))
                self.assertNotIn("synthetic-secret", result.stdout + result.stderr)

    def test_publish_valid_hyphenated_labels_and_path_glob_are_one_safe_request(self):
        base = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "domain-a", "OCI_REGION": "us-test-1", "REFERENCE_ENDPOINT": "nested/a[1]*?"}
        result = self._run(["bash", str(PUBLISH)], base)
        calls = [c for c in self._calls() if c["command"] == "curl"]
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, [])
        safe = self._run(["bash", str(PUBLISH)], {**base, "REFERENCE_ENDPOINT": "nested/a[1]*"})
        calls = [c for c in self._calls() if c["command"] == "curl"]
        self.assertEqual(safe.returncode, 0, safe.stderr)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        args = call["args"]
        self.assertEqual(args[-1], "https://domain-a.device.iot.us-test-1.oci.oraclecloud.com/nested/a[1]*")
        self.assertIn("--globoff", args)
        self.assertIn("--proto", args)
        self.assertIn("=https", args)
        self.assertEqual(args[args.index("--connect-timeout") + 1], "10")
        self.assertEqual(args[args.index("--max-time") + 1], "30")
        self.assertEqual(call["stdin"], "Authorization: Basic " + base64.b64encode(b"synthetic-user:synthetic-secret").decode() + "\n")
        # DNS label length boundaries remain valid and are used verbatim.
        boundary = self._run(["bash", str(PUBLISH)], {**base, "DOMAIN_SHORT_ID": "a" * 63, "OCI_REGION": "x", "REFERENCE_ENDPOINT": "path"})
        boundary_call = [c for c in self._calls() if c["command"] == "curl"][1]
        self.assertEqual(boundary.returncode, 0, boundary.stderr)
        self.assertEqual(boundary_call["args"][-1], f"https://{'a' * 63}.device.iot.x.oci.oraclecloud.com/path")

    def test_publish_rejects_endpoint_query_fragment_control_and_whitespace(self):
        base = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "domain-a", "OCI_REGION": "us-test-1"}
        for endpoint in ("path?query", "path#fragment", "path\nheader", "path with-space", "https://host/path"):
            with self.subTest(endpoint=endpoint):
                result = self._run(["bash", str(PUBLISH)], {**base, "REFERENCE_ENDPOINT": endpoint})
                self.assertEqual(result.returncode, 2)
                self.assertFalse(any(c["command"] == "curl" for c in self._calls()))

    def test_publish_url_has_expected_https_host(self):
        env = {"DEVICE_USER": "synthetic-user", "DEVICE_SECRET": "synthetic-secret", "DOMAIN_SHORT_ID": "synthetic-domain", "OCI_REGION": "us-test-1"}
        self._run(["bash", str(PUBLISH)], env)
        call = next((item for item in self._calls() if item["command"] == "curl"), {})
        url = call.get("args", [])[-1]
        self._assert_condition(url.startswith("https://") and ".device.iot." in url and ".oci.oraclecloud.com/" in url, "publish_https_url_constructed")


def parse_utc(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def strict_json(value):
    def reject_constant(constant):
        raise ValueError(f"Non-standard JSON constant: {constant}")
    return json.loads(value, parse_constant=reject_constant)


if __name__ == "__main__":
    unittest.main(verbosity=2)
