#!/usr/bin/env python3
"""Execute the documented gateway recipe with synthetic OCI pages and real jq.

No OCI SDK, credentials or network service is used. This proves the published
Bash/jq/helper path with fixtures, not the shape of a live service response.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / 'references/cli-workflows.md'
TIME = '2026-04-22T12:00:00Z'


def adapter(identity='adapter1'):
    return {'id': identity, 'display-name': 'line-gateway-adapter',
            'iot-domain-id': 'domain1', 'lifecycle-state': 'ACTIVE'}


def gateway(identity='gateway1', adapter_id='adapter1'):
    return {'id': identity, 'display-name': 'line-gateway-01',
            'digital-twin-adapter-id': adapter_id, 'connectivity-type': 'GATEWAY'}


def page(rows, token=None, requested=None, exit_code=0):
    return {'body': {'data': {'items': rows}, 'opc-next-page': token},
            'requested': requested, 'exit': exit_code}


class GatewayWorkflow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='iot-gateway-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.root / 'home').mkdir()
        (self.root / 'scripts').symlink_to(ROOT / 'scripts', target_is_directory=True)
        jq = shutil.which('jq')
        self.assertIsNotNone(jq, 'real jq is required for gateway workflow acceptance')
        (self.bin / 'jq').symlink_to(jq)
        self.calls = self.root / 'calls.jsonl'
        self.helper_calls = self.root / 'helper.jsonl'
        self.fixtures = self.root / 'fixtures.json'
        mock = self.bin / 'oci'
        mock.write_text('#!' + sys.executable + '\n' + '''import json, os, pathlib, sys
args = sys.argv[1:]
f = json.loads(pathlib.Path(os.environ['FIXTURES']).read_text())
log = pathlib.Path(os.environ['CALLS'])
prior = [json.loads(row) for row in log.read_text().splitlines()] if log.exists() else []
base = ['--auth', 'instance_principal', '--region', 'us-test-1', 'iot']
assert args[:5] == base, args
kind, operation = args[5:7]
if operation == 'list':
    key = 'adapters' if kind == 'digital-twin-adapter' else 'gateways'
    index = sum(row[5:7] == [kind, 'list'] for row in prior)
    entry = f[key][index]
    filters = ['--display-name', 'line-gateway-adapter'] if key == 'adapters' else ['--connectivity-type', 'GATEWAY']
    paging = ['--page', entry['requested']] if entry['requested'] else []
    expected = base + [kind, 'list', '--iot-domain-id', 'domain1'] + filters + paging + ['--output', 'json']
else:
    assert operation == 'get-content' and kind == 'digital-twin-instance', args
    expected = base + [kind, operation, '--digital-twin-instance-id', f['expected_twin'], '--should-include-metadata', 'true', '--output', 'json']
    entry = f['content']
assert args == expected, (args, expected)
with log.open('a') as out:
    out.write(json.dumps(args) + '\\n')
body = entry['body']
sys.stdout.write(body if isinstance(body, str) else json.dumps(body))
sys.stderr.write('private-service-error-canary')
sys.exit(entry.get('exit', 0))
''')
        mock.chmod(0o700)
        helper = self.bin / 'python3'
        helper.write_text('#!' + sys.executable + '\n' +
                          'import json, os, pathlib, stat, sys\n' +
                          "source = pathlib.Path(sys.argv[sys.argv.index('--input') + 1])\n" +
                          "entry = {'args': sys.argv[1:], 'file_mode': stat.S_IMODE(source.stat().st_mode), 'dir_mode': stat.S_IMODE(source.parent.stat().st_mode)}\n" +
                          "with open(os.environ['HELPER_CALLS'], 'a') as out: out.write(json.dumps(entry) + '\\n')\n" +
                          'os.execv(' + repr(sys.executable) + ', [' + repr(sys.executable) + '] + sys.argv[1:])\n')
        helper.chmod(0o700)
        self.env = {'PATH': str(self.bin) + ':/usr/bin:/bin',
                    'HOME': str(self.root / 'home'), 'TMPDIR': str(self.root), 'OCI_CLI_CONFIG_FILE': str(self.root / 'home/config'),
                    'FIXTURES': str(self.fixtures), 'CALLS': str(self.calls),
                    'HELPER_CALLS': str(self.helper_calls), 'PYTHONDONTWRITEBYTECODE': '1',
                    'PYTHONNOUSERSITE': '1', 'LC_ALL': 'C', 'TZ': 'UTC'}
        self.record = {'sample': {'temperatureC': 0, 'observedAt': TIME},
                       '_metadata': {'timeLastHeard': '2026-04-22T14:00:00Z'}}

    def run_recipe(self, adapters=None, gateways=None, content=None, known=False, budgets=(3, 3)):
        status_file = self.root / 'caller-status'
        if status_file.exists():
            status_file.unlink()
        self.fixtures.write_text(json.dumps({
            'adapters': adapters if adapters is not None else [page([adapter()])],
            'gateways': gateways if gateways is not None else [page([gateway()])],
            'expected_twin': 'gateway1',
            'content': content if content is not None else {'body': {'data': self.record}}}))
        recipe_name = 'KNOWN-TWIN-SELECT' if known else 'GATEWAY-READ'
        match = re.search(r'<!-- recipe: ' + recipe_name + r' -->\s*```bash\n(.*?)\n```', DOC.read_text(), re.S)
        self.assertIsNotNone(match, 'documented entry point is required')
        code = match[1].replace('<digital_twin_instance_ocid>', 'gateway1')
        # Choose small finite budgets at the public interface, without editing functions.
        code = code.replace('sample.observedAt 10 10', 'sample.observedAt %d %d' % budgets)
        preamble = 'OCI_CLI_GLOBAL_ARGS=(--auth instance_principal)\nOCI_REGION=us-test-1\nIOT_DOMAIN_ID=domain1\n'
        # A status file proves control returned to the interactive caller.
        tail = '\nstatus=$?\nprintf "%s" "$status" > caller-status\nexit "$status"\n'
        result = subprocess.run(['/bin/bash', '-c', preamble + code + tail], cwd=self.root,
                                env=self.env, text=True, capture_output=True, timeout=20)
        self.assertNotIn('private-service-error-canary', result.stdout + result.stderr)
        self.commands = [json.loads(line) for line in self.calls.read_text().splitlines()]
        decoder = json.JSONDecoder()
        rest = result.stderr.lstrip()
        self.summaries = []
        while rest.startswith('{'):
            summary, end = decoder.raw_decode(rest)
            self.summaries.append(summary)
            rest = rest[end:].lstrip()
        self.assertEqual((self.root / 'caller-status').read_text(), str(result.returncode))
        self.assertEqual(list(self.root.glob('iot-gateway-read.*')), [])
        self.assertEqual(list(self.root.glob('iot-twin-content.*')), [])
        if self.helper_calls.exists():
            invocation = json.loads(self.helper_calls.read_text().splitlines()[-1])
            self.assertEqual(invocation['file_mode'], 0o600)
            self.assertEqual(invocation['dir_mode'], 0o700)
            self.assertIn('--property-key', invocation['args'])
        return result

    def assert_stopped(self, result, code=2):
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertFalse(any('get-content' in command for command in self.commands))
        self.assertFalse(self.helper_calls.exists())

    def test_sourcing_defines_functions_without_acquisition(self):
        result = subprocess.run(['/bin/bash', '-c', 'source scripts/gateway_read.sh'],
                                cwd=self.root, env=self.env, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.helper_calls.exists())
        self.assertEqual(list(self.root.glob('iot-*-*.*')), [])

    def test_sparse_pages_separate_budgets_exact_join_and_selected_instance(self):
        result = self.run_recipe(
            adapters=[page([], 'a'), page([dict(adapter('decoy'), **{'display-name': 'other'})], 'b', 'a'),
                      page([adapter(), adapter()], requested='b')],
            gateways=[page([], 'x'), page([gateway('decoy', 'another-adapter')], 'y', 'x'),
                      page([gateway(), gateway()], requested='y')])
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['latest_timestamp'], '2026-04-22T12:00:00+00:00')
        self.assertEqual(out['selected_value'], 0)
        self.assertEqual(out['record'], self.record)
        self.assertEqual([(s['pages'], s['inspected'], s['reason'], s['distinct_ids']) for s in self.summaries],
                         [(3, 3, 'complete', ['adapter1']), (3, 3, 'complete', ['gateway1'])])
        self.assertEqual(len(self.commands), 7)
        self.assertEqual(self.commands[-1][7:9], ['--digital-twin-instance-id', 'gateway1'])

    def test_string_etag_and_bare_envelope_return_identical_property_record(self):
        # The helper must unwrap the content, never return the outer ETag envelope.
        result = self.run_recipe(content={'body': {'data': self.record, 'etag': 'synthetic-etag'}})
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['record'], self.record)
        self.assertEqual(out['selected_value'], 0)
        self.assertEqual(out['latest_timestamp'], '2026-04-22T12:00:00+00:00')

    def test_duplicate_adapter_name_requires_choice(self):
        self.assert_stopped(self.run_recipe(adapters=[page([adapter(), adapter('adapter2')])]))
        self.assertEqual(self.summaries[0]['distinct_ids'], ['adapter1', 'adapter2'])

    def test_second_distinct_gateway_requires_choice(self):
        self.assert_stopped(self.run_recipe(gateways=[page([gateway(), gateway('gateway2')])]))
        self.assertEqual(self.summaries[-1]['distinct_ids'], ['gateway1', 'gateway2'])

    def test_one_empty_page_exhausts_only_the_selected_budget(self):
        for kind, budgets, calls in [('adapters', (1, 3), 1), ('gateways', (3, 1), 2)]:
            with self.subTest(kind=kind):
                self.calls.unlink(missing_ok=True)
                rows = [adapter()] if kind == 'adapters' else [gateway()]
                entries = [page([], 'next'), page(rows, requested='next')]
                self.assert_stopped(self.run_recipe(budgets=budgets, **{kind: entries}))
                self.assertEqual(len(self.commands), calls)
                last = self.summaries[-1]
                self.assertEqual((last['pages'], last['inspected'], last['reason']), (1, 0, 'budget'))

    def test_incomplete_scans_never_proceed_even_with_a_match(self):
        scenarios = [([page([], 'again'), page([adapter()], 'again', 'again')], 'repeated_token'),
                     ([page([adapter()], exit_code=1)], 'read_failed'),
                     ([page([adapter()], 'a'), page([], 'b', 'a'), page([], 'c', 'b')], 'budget')]
        for entries, reason in scenarios:
            for kind in ('adapters', 'gateways'):
                with self.subTest(kind=kind, reason=reason):
                    # Preserve each run independently; clear only this fixture's logs.
                    for path in (self.calls, self.helper_calls):
                        if path.exists():
                            path.unlink()
                    if kind == 'gateways':
                        entries_for_kind = json.loads(json.dumps(entries))
                        for entry in entries_for_kind:
                            entry['body']['data']['items'] = [gateway() for _ in entry['body']['data']['items']]
                    else:
                        entries_for_kind = entries
                    self.assert_stopped(self.run_recipe(**{kind: entries_for_kind}))
                    self.assertEqual(self.summaries[-1]['reason'], reason)
                    self.assertEqual(self.summaries[-1]['pages'], len(entries))
                    self.assertEqual(len(self.commands), len(entries) + (kind == 'gateways'))

    def test_complete_no_match_stops(self):
        self.assert_stopped(self.run_recipe(gateways=[page([gateway('decoy', 'other')])]), 1)
        self.assertEqual(self.summaries[-1]['inspected'], 1)
        self.assertEqual(self.summaries[-1]['distinct_ids'], [])

    def test_incomplete_adapter_row_cannot_confirm_a_unique_match(self):
        incomplete = adapter('unclassified')
        del incomplete['iot-domain-id']
        result = self.run_recipe(adapters=[page([adapter()], 'next'), page([incomplete], requested='next')])
        self.assert_stopped(result)
        self.assertEqual(self.summaries[-1]['reason'], 'invalid_page')

    def test_incomplete_gateway_row_cannot_confirm_a_unique_match(self):
        incomplete = gateway('unclassified')
        del incomplete['digital-twin-adapter-id']
        result = self.run_recipe(gateways=[page([gateway(), incomplete])])
        self.assert_stopped(result)
        self.assertEqual(self.summaries[-1]['reason'], 'invalid_page')

    def test_failed_get_cannot_consume_stale_export(self):
        stale = self.root / 'twin-content.json'
        stale.write_text(json.dumps({'data': self.record}))
        result = self.run_recipe(content={'body': json.dumps({'data': self.record}), 'exit': 1})
        self.assertEqual(result.returncode, 2)
        self.assertIn('content GET failed', result.stderr)
        self.assertFalse(self.helper_calls.exists())
        self.assertEqual(json.loads(stale.read_text()), {'data': self.record})

    def test_known_twin_uses_same_fresh_capture(self):
        result = self.run_recipe(known=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.commands), 1)
        out = json.loads(result.stdout)
        self.assertEqual(out['selected_value'], 0)
        self.assertEqual(out['record'], self.record)
        self.assertEqual(out['latest_timestamp'], '2026-04-22T12:00:00+00:00')

    def test_known_twin_failed_get_rejects_stale_export(self):
        stale = self.root / 'twin-content.json'
        stale.write_text(json.dumps({'data': self.record}))
        result = self.run_recipe(known=True, content={'body': '{"data":', 'exit': 1})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(len(self.commands), 1)
        self.assertFalse(self.helper_calls.exists())
        self.assertEqual(json.loads(stale.read_text()), {'data': self.record})

    def test_partial_get_stops_before_helper(self):
        result = self.run_recipe(content={'body': '{"data":'})
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.helper_calls.exists())
        self.assertIn('incomplete or invalid', result.stderr)

    def test_metadata_only_has_no_eligible_property(self):
        result = self.run_recipe(content={'body': {'data': {'_metadata': self.record['_metadata']}}})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(self.helper_calls.exists())
        self.assertNotIn('selected_value', result.stdout)

    def test_etag_only_has_no_eligible_property(self):
        result = self.run_recipe(content={'body': {'etag': 'synthetic-etag'}})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn('selected_value', result.stdout)

    def test_undated_property_retains_unknown_ordering_status(self):
        result = self.run_recipe(content={'body': {'data': {'sample': {'temperatureC': 0}}}})
        self.assertEqual(result.returncode, 2, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['selected_value'], 0)
        self.assertIsNone(out['latest_timestamp'])
        self.assertFalse(out['latest_overall_known'])

    def test_worked_manual_answers_preserve_evidence_limits(self):
        text = DOC.read_text()
        forwarding = text.split('Worked forwarding case:')[1].split('Raw pages,')[0]
        self.assertIn('`INDIRECT`', forwarding)
        self.assertIn('one configured gateway', forwarding)
        self.assertIn('no forwarding log or ingress trace', forwarding)
        self.assertIn('The forwarding gateway for this report is unknown.', forwarding)
        for filename in ('cli-workflows.md', 'resilience-guidance.md'):
            cleanup = (ROOT / 'references' / filename).read_text().split('## Cleanup Ordering')[1].split('## ')[0]
            cleanup = ' '.join(cleanup.split())
            for phrase in ('exact target', 'work request', 'successful terminal state', 'DELETED', 'unresolved'):
                self.assertIn(phrase, cleanup)
            example = cleanup.split('Worked case:')[1]
            self.assertIn('active instance list is empty', example)
            self.assertIn('exact target OCID still returns `ACTIVE`', example)
            self.assertIn('Keep its adapter and model', example)
            self.assertIn('until the applicable work request succeeds', example)
            self.assertIn('exact read confirms a documented deleted or gone outcome', example)


if __name__ == '__main__':
    unittest.main()
