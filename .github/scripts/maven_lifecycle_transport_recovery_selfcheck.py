#!/usr/bin/env python3
"""Negative and real-controller regression checks for lifecycle throttling."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import dependency_recovery as recovery
import maven_lifecycle_transport_recovery as subject

ROOT = Path(__file__).resolve().parents[2]
CONFIG = recovery.load_recovery_config()
ERROR = ('[ERROR] The following artifacts could not be resolved: '
         'org.apache.maven.plugins:maven-jar-plugin:pom:3.5.1 (absent): '
         'Could not transfer artifact org.apache.maven.plugins:maven-jar-plugin:pom:3.5.1 '
         'from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 429')


def fixture(name='Java 25 current-LTS full verify'):
    primary, evidence, command = subject.SCOPE[name]
    job = {'id': 17, 'name': name, 'status': 'completed', 'conclusion': 'failure', 'steps': [
        {'name': 'Verify checksum-pinned Maven wrapper', 'number': 6, 'status': 'completed', 'conclusion': 'success'},
        {'name': primary, 'number': 7, 'status': 'completed', 'conclusion': 'failure',
         'started_at': '2026-12-27T23:19:53Z', 'completed_at': '2026-12-27T23:22:15Z'},
        {'name': evidence, 'number': 8, 'status': 'completed', 'conclusion': 'skipped'},
        {'name': 'Upload evidence', 'number': 10, 'status': 'completed', 'conclusion': 'success'},
    ]}
    lines = [
        '##[group]Run python3 .github/scripts/run_maven_with_retries.py ./mvnw -B -ntp ' + command,
        '\x1b[36;1mpython3 .github/scripts/run_maven_with_retries.py ./mvnw -B -ntp ' + command + '\x1b[0m',
        'shell: /usr/bin/bash -e {0}', '##[endgroup]',
        '[ERROR] BUILD FAILURE', ERROR,
        '##[warning]' + subject.MARKERS[0],
        '[ERROR] BUILD FAILURE', ERROR,
        '##[warning]' + subject.MARKERS[1],
        '[ERROR] BUILD FAILURE', ERROR,
        '##[error]' + subject.MARKERS[2],
        '##[error]Process completed with exit code 1.',
    ]
    logs = '\n'.join('2026-12-27T23:20:01.1234567Z ' + line for line in lines)
    # Adjacent upload step is outside the API interval and has its own group.
    logs += '\n2026-12-27T23:22:16Z ##[group]Run actions/upload-artifact@fixture\n'
    return job, logs


def classify(job, logs):
    return recovery.classify_leaf_job_failure(job, logs, CONFIG)


class LifecycleTests(unittest.TestCase):
    def assert_rejected(self, job, logs):
        result = subject.classify_maven_lifecycle_failure(job, logs)
        self.assertFalse(result and result.get('transient'), result)

    def test_all_four_exact_job_scopes_are_registered(self):
        for name in subject.SCOPE:
            with self.subTest(name=name):
                job, logs = fixture(name)
                self.assertTrue(classify(job, logs)['transient'])
                self.assertEqual(classify(job, logs)['signatures'], ['maven-central-lifecycle-429-exhausted'])

    def test_real_controller_keeps_two_attempt_cap(self):
        job, logs = fixture()
        gate = {'id': 18, 'name': 'ci-gate', 'status': 'completed', 'conclusion': 'failure'}
        run = {'status': 'completed', 'conclusion': 'failure', 'run_attempt': 1}
        self.assertTrue(recovery.classify_run_failure(run, [job, gate], {17: logs}, 'ci-gate', CONFIG)['rerunnable'])
        run['run_attempt'] = 2
        self.assertFalse(recovery.classify_run_failure(run, [job, gate], {17: logs}, 'ci-gate', CONFIG)['rerunnable'])
        self.assertEqual(CONFIG['maxRunAttempts'], 2)

    def test_real_controller_rejects_mixed_deterministic_leaf(self):
        job, logs = fixture()
        other = copy.deepcopy(job); other['id'] = 19
        gate = {'id': 18, 'name': 'ci-gate', 'conclusion': 'failure'}
        run = {'status': 'completed', 'conclusion': 'failure', 'run_attempt': 1}
        result = recovery.classify_run_failure(run, [job, other, gate], {17: logs, 19: logs.replace('HTTP Status: 429', 'HTTP Status: 404')}, 'ci-gate', CONFIG)
        self.assertFalse(result['rerunnable'])

    def test_unregistered_job_never_uses_transport_exception(self):
        job, logs = fixture(); job['name'] = 'Arbitrary privileged build'
        self.assertIsNone(subject.classify_maven_lifecycle_failure(job, logs))
        self.assertFalse(classify(job, logs)['transient'])

    def test_only_exact_command_may_supply_evidence(self):
        job, logs = fixture()
        for old, new in [(' -ntp verify', ' -ntp test'), ('run_maven_with_retries.py', 'other.py'), ('./mvnw', 'mvn'), (' -ntp verify', ' -ntp verify --skip-tests')]:
            with self.subTest(new=new): self.assert_rejected(job, logs.replace(old, new))

    def test_success_or_live_job_is_not_retried(self):
        for field, value in [('conclusion', 'success'), ('conclusion', 'cancelled'), ('status', 'in_progress'), ('status', None)]:
            job, logs = fixture(); job[field] = value
            self.assert_rejected(job, logs)

    def test_missing_ambiguous_or_executed_evidence_step_is_not_prevalidation_failure(self):
        for mode in ('missing', 'duplicate', 'success', 'failure', 'queued'):
            job, logs = fixture()
            if mode == 'missing': del job['steps'][2]
            elif mode == 'duplicate': job['steps'].append(copy.deepcopy(job['steps'][2]))
            elif mode == 'queued': job['steps'][2]['status'] = 'queued'
            else: job['steps'][2]['conclusion'] = mode
            with self.subTest(mode=mode): self.assert_rejected(job, logs)

    def test_duplicate_primary_and_independent_step_failure_rejected(self):
        job, logs = fixture(); job['steps'].append(copy.deepcopy(job['steps'][1]))
        self.assert_rejected(job, logs)
        job, logs = fixture(); job['steps'][0]['conclusion'] = 'failure'
        self.assert_rejected(job, logs)
        job, logs = fixture(); job['steps'][-1]['conclusion'] = 'failure'
        self.assert_rejected(job, logs)

    def test_missing_or_non_array_steps_do_not_match(self):
        for value in (None, [], 'steps'):
            job, logs = fixture(); job['steps'] = value
            self.assert_rejected(job, logs)
        job, logs = fixture(); job['steps'].append(None)
        self.assert_rejected(job, logs)

    def test_step_order_and_integer_numbers_required(self):
        for index, value in ((1, True), (1, 0), (1, '7'), (1, 9), (2, 7), (2, '8'), (2, None)):
            job, logs = fixture(); job['steps'][index]['number'] = value
            with self.subTest(index=index, value=value): self.assert_rejected(job, logs)

    def test_transport_errors_are_exclusive_and_exact_central(self):
        job, logs = fixture()
        for old, new in [('HTTP Status: 429','HTTP Status: 401'), ('HTTP Status: 429','HTTP Status: 404'),
                         ('https://repo.maven.apache.org/maven2', 'https://attacker.invalid/maven2'),
                         ('[ERROR]', '[WARNING]'), ('Could not transfer artifact','Could not find artifact')]:
            with self.subTest(new=new): self.assert_rejected(job, logs.replace(old,new))

    def test_test_compiler_scanner_checksum_and_unknown_errors_never_retry(self):
        job, logs = fixture()
        for message in ('[ERROR] There are test failures', '[ERROR] COMPILATION ERROR',
                        '[ERROR] Tests run: 20, Failures: 1, Errors: 0', '[ERROR] checksum validation failed',
                        '[ERROR] HIGH vulnerability found', '[ERROR] unknown terminal issue',
                        '##[error]independent runner error'):
            contaminated = logs.replace('##[error]Process completed', message + '\n2026-12-27T23:20:02Z ##[error]Process completed')
            with self.subTest(message=message): self.assert_rejected(job, contaminated)

    def test_all_three_exhaustion_markers_are_required_once(self):
        job, logs = fixture()
        for marker in subject.MARKERS:
            self.assert_rejected(job, logs.replace(marker, 'not exhausted'))
            self.assert_rejected(job, logs.replace(marker, marker + ' ' + marker))

    def test_exact_two_runner_errors_are_required(self):
        job, logs = fixture()
        self.assert_rejected(job, logs.replace('##[error]Process completed with exit code 1.', 'ordinary output'))
        self.assert_rejected(job, logs.replace('exit code 1.', 'exit code 2.'))

    def test_missing_duplicate_or_neighbor_group_cannot_supply_proof(self):
        job, logs = fixture()
        self.assert_rejected(job, logs.replace('##[group]Run python3', 'Run python3'))
        self.assert_rejected(job, logs + logs)
        self.assert_rejected(job, logs.replace('2026-12-27T23:20:01.1234567Z', '2026-12-27T23:22:17Z'))

    def test_unstamped_line_inside_command_is_not_trusted_evidence(self):
        job, logs = fixture()
        self.assert_rejected(job, logs.replace('2026-12-27T23:20:01.1234567Z [ERROR]', '[ERROR]', 1))

    def test_missing_malformed_or_reversed_step_times_fail_closed(self):
        for field, value in [('started_at', None), ('completed_at','bad'), ('started_at','2026-12-27T23:23:00Z'), ('started_at','2026-12-27T23:19:53')]:
            job, logs = fixture(); job['steps'][1][field] = value
            self.assert_rejected(job, logs)

    def test_adjacent_group_does_not_contaminate_proven_step(self):
        job, logs = fixture()
        logs += '2026-12-27T23:22:16Z [ERROR] separate fixture text\n'
        self.assertTrue(classify(job, logs)['transient'])

    def test_hardening_is_explicitly_registered_without_global_step_allowlist(self):
        config = json.loads((ROOT / '.github/dependency-governance.json').read_text())
        workflow = (ROOT / '.github/workflows/dependency-governance.yml').read_text()
        for filename in ('maven_lifecycle_transport_recovery.py', 'maven_lifecycle_transport_recovery_selfcheck.py'):
            path = '.github/scripts/' + filename
            self.assertIn(path, config['manualReviewPaths'])
            self.assertIn(path, workflow)
        self.assertIn('python .github/scripts/maven_lifecycle_transport_recovery_selfcheck.py', workflow)
        self.assertNotIn(subject.FULL, CONFIG['transientSteps'])
        self.assertNotIn(subject.FAST, CONFIG['transientSteps'])


class NativeControllerTests(unittest.TestCase):
    def test_actual_recovery_controller_requests_one_failed_job_retry(self):
        from dependency_recovery_selfcheck import canonical_fixture, workflow_run, FakeApi, gate
        native = canonical_fixture()
        job, logs = fixture()
        run = workflow_run(native)
        api = FakeApi(native, run=run, jobs=[job, gate()])
        result = recovery.recover_pull(api, native['pull']['number'], recovery.load_config(), CONFIG, True, lambda _api, _id: logs)
        self.assertEqual(api.reruns, [run['id']])
        self.assertEqual(result['actions'][0]['state'], 'rerun-requested')
        run['run_attempt'] = 2
        result = recovery.recover_pull(api, native['pull']['number'], recovery.load_config(), CONFIG, True, lambda _api, _id: logs)
        self.assertEqual(api.reruns, [run['id']])
        self.assertEqual(result['actions'], [])

    def test_unsigned_stale_or_control_plane_subjects_never_request_retry(self):
        from dependency_recovery_selfcheck import canonical_fixture, workflow_run, FakeApi, gate
        for kind in ('unsigned', 'stale', 'protected'):
            native = canonical_fixture(); job, logs = fixture()
            if kind == 'unsigned': native['commit']['commit']['verification']['verified'] = False
            if kind == 'stale': native['commit']['parents'][0]['sha'] = 'c' * 40
            api = FakeApi(native, run=workflow_run(native), jobs=[job, gate()])
            if kind == 'protected':
                original = api.paginate
                api.paginate = lambda path, selector=None: [{'filename': '.github/workflows/security.yml'}] if '/files' in path else original(path, selector)
            result = recovery.recover_pull(api, native['pull']['number'], recovery.load_config(), CONFIG, True, lambda _api, _id: logs)
            self.assertTrue(result['skipped'])
            self.assertFalse(api.reruns)

    def test_dry_run_cannot_mutate_even_with_valid_transport_proof(self):
        from dependency_recovery_selfcheck import canonical_fixture, workflow_run, FakeApi, gate
        native = canonical_fixture(); job, logs = fixture()
        api = FakeApi(native, run=workflow_run(native), jobs=[job, gate()])
        result = recovery.recover_pull(api, native['pull']['number'], recovery.load_config(), CONFIG, False, lambda _api, _id: logs)
        self.assertFalse(api.reruns)
        self.assertEqual(result['actions'][0]['state'], 'dry-run')


if __name__ == '__main__':
    unittest.main(verbosity=2)
