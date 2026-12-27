#!/usr/bin/env python3
"""Transport contract tests: durable intent is never appended to a bot command."""
from __future__ import annotations

import copy
from dataclasses import replace
import json
import os
import unittest
from unittest.mock import patch

import dependabot_refresh_delivery as d
import dependency_governance as g

CONFIG = g.load_config()
HEAD, BASE = 'a' * 40, 'b' * 40
USER = {'login': CONFIG['ownerApprovalLogin'], 'id': CONFIG['ownerApprovalUserId']}
BOT = {'login': CONFIG['botLogin'], 'id': CONFIG['botUserId']}
REPO = 'fixture/qa'


def comment(identity, body, **changes):
    return {'id': identity, 'body': body, 'user': copy.deepcopy(USER),
            'performed_via_github_app': None, **changes}


def intent(identity=10, command='rebase', head=HEAD, base=BASE):
    return comment(identity, f'@dependabot {command}\n\n<!-- dependency-owner-refresh:v1:{head}:{base}:{command} -->\nAudit explanation.')


class API:
    repository = REPO
    def __init__(self):
        self.pull = {'number': 7, 'state': 'open', 'user': BOT,
                     'head': {'sha': HEAD, 'repo': {'full_name': REPO}},
                     'base': {'ref': CONFIG['baseBranch'], 'repo': {'full_name': REPO}}}
        self.rows = [intent()]
        self.posts = []
        self.patches = []
        self.reads = 0
        self.fail = None
        self.on_patch = lambda: None
    def get(self, path):
        if path == 'https://api.github.com/user':
            return copy.deepcopy(USER)
        if path == '/pulls/7':
            self.reads += 1
            return copy.deepcopy(self.pull)
        if path.startswith('/issues/comments/'):
            return copy.deepcopy(next(row for row in self.rows if row['id'] == int(path.rsplit('/', 1)[1])))
        raise AssertionError(path)
    def paginate(self, path):
        assert path == '/issues/7/comments', path
        return copy.deepcopy(self.rows)
    def post(self, path, payload):
        assert path == '/issues/7/comments', path
        self.posts.append(copy.deepcopy(payload))
        if self.fail == 'before':
            raise g.GovernanceError('ambiguous transport failure')
        row = comment(max(row['id'] for row in self.rows) + 1, payload['body'])
        self.rows.append(row)
        if self.fail == 'after':
            raise g.GovernanceError('response lost')
        return copy.deepcopy(row)
    def patch(self, path, payload):
        identity = int(path.rsplit('/', 1)[1])
        row = next(row for row in self.rows if row['id'] == identity)
        self.patches.append(copy.deepcopy(payload))
        row['body'] = payload['body']
        self.on_patch()
        if self.fail == 'receipt' and self.posts:
            raise g.GovernanceError('receipt readback unavailable')
        return copy.deepcopy(row)
    def assessment(self):
        return g.Assessment(pull=copy.deepcopy(self.pull), base_sha=BASE, files=[], ecosystem='maven',
                            provenance={'reasons': [d.STALE]}, metadata={'eligible': True},
                            semantic={'eligible': False}, qualification=None)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.api = API()
    def run_delivery(self):
        return d.deliver(self.api, self.api, self.api.assessment(), CONFIG)
    def test_literal_command_and_distinct_write_ahead_receipt(self):
        result = self.run_delivery()
        self.assertEqual(result['decision'], 'delivered')
        self.assertEqual(self.api.posts, [{'body': '@dependabot rebase'}])
        self.assertIn('"state":"sending"', self.api.patches[0]['body'])
        self.assertIn('"state":"delivered"', self.api.patches[1]['body'])
        self.assertEqual(self.run_delivery()['decision'], 'already-delivered')
        self.assertEqual(len(self.api.posts), 1)
    def test_newest_native_intent_owns_escalation(self):
        self.api.rows.append(intent(12, 'recreate'))
        self.run_delivery()
        self.assertEqual(self.api.posts, [{'body': '@dependabot recreate'}])
    def test_main_advance_does_not_duplicate_head_bound_delivery(self):
        self.run_delivery()
        assessment = replace(self.api.assessment(), base_sha='c' * 40)
        self.assertEqual(d.deliver(self.api, self.api, assessment, CONFIG)['decision'], 'already-delivered')
        self.assertEqual(len(self.api.posts), 1)
    def test_lost_post_response_is_recovered_without_replay(self):
        self.api.fail = 'after'
        with self.assertRaises(g.GovernanceError): self.run_delivery()
        self.api.fail = None
        self.assertEqual(self.run_delivery()['decision'], 'recovered-delivery')
        self.assertEqual(len(self.api.posts), 1)
    def test_unknown_post_failure_is_never_replayed(self):
        self.api.fail = 'before'
        with self.assertRaises(g.GovernanceError): self.run_delivery()
        self.api.fail = None
        with self.assertRaisesRegex(g.GovernanceError, 'refusing automatic replay'): self.run_delivery()
        self.assertEqual(len(self.api.posts), 1)
    def test_lost_final_receipt_response_is_safe(self):
        self.api.fail = 'receipt'
        with self.assertRaises(g.GovernanceError): self.run_delivery()
        self.api.fail = None
        self.assertEqual(self.run_delivery()['decision'], 'already-delivered')
        self.assertEqual(len(self.api.posts), 1)
    def test_existing_native_standalone_command_is_adopted(self):
        self.api.rows.append(comment(11, '@dependabot rebase'))
        self.assertEqual(self.run_delivery()['decision'], 'recovered-delivery')
        self.assertFalse(self.api.posts)
    def test_unrelated_older_command_is_not_reused(self):
        self.api.rows.insert(0, comment(5, '@dependabot rebase'))
        self.assertEqual(self.run_delivery()['decision'], 'delivered')
    def test_app_comment_never_supplies_native_owner_intent(self):
        self.api.rows[0]['performed_via_github_app'] = {'id': 1}
        self.assertEqual(self.run_delivery()['decision'], 'no-native-owner-intent')
        self.assertFalse(self.api.posts)
    def test_missing_provenance_is_not_native_owner_proof(self):
        del self.api.rows[0]['performed_via_github_app']
        self.assertEqual(self.run_delivery()['decision'], 'no-native-owner-intent')
    def test_wrong_owner_is_rejected(self):
        for change in ({'login': 'attacker'}, {'id': 1}):
            self.api = API(); self.api.rows[0]['user'].update(change)
            self.assertEqual(self.run_delivery()['decision'], 'no-native-owner-intent')
    def test_wrong_head_intent_is_preserved(self):
        self.api.rows = [intent(head='c' * 40)]
        self.assertEqual(self.run_delivery()['decision'], 'no-native-owner-intent')
    def test_unsafe_provenance_or_unsigned_metadata_never_delivers(self):
        for reasons, metadata in (([], True), ([d.STALE, 'unsigned'], True), ([d.STALE], False)):
            assessment = self.api.assessment(); assessment.provenance['reasons'] = reasons
            assessment.metadata['eligible'] = metadata
            self.assertEqual(d.deliver(self.api, self.api, assessment, CONFIG)['decision'], 'not-a-qualified-refresh-subject')
            self.assertFalse(self.api.posts)
    def test_head_race_after_reservation_stops_command(self):
        self.api.on_patch = lambda: self.api.pull['head'].update(sha='c' * 40)
        with self.assertRaisesRegex(g.GovernanceError, 'PR changed'): self.run_delivery()
        self.assertFalse(self.api.posts)
    def test_duplicate_inventory_rejected(self):
        self.api.rows.append(copy.deepcopy(self.api.rows[0]))
        with self.assertRaisesRegex(g.GovernanceError, 'duplicate'): self.run_delivery()
    def test_multiple_native_deliveries_fail_closed(self):
        self.api.rows += [comment(11, '@dependabot rebase'), comment(12, '@dependabot rebase')]
        with self.assertRaisesRegex(g.GovernanceError, 'ambiguous standalone'): self.run_delivery()
        self.assertFalse(self.api.posts)
    def test_missing_delivered_comment_is_not_reposted(self):
        self.run_delivery(); self.api.rows.pop()
        with self.assertRaisesRegex(g.GovernanceError, 'lost its native comment'): self.run_delivery()
        self.assertEqual(len(self.api.posts), 1)
    def test_malformed_intent_is_not_a_command(self):
        self.api.rows[0]['body'] = self.api.rows[0]['body'].replace('@dependabot rebase', '@dependabot ignore')
        with self.assertRaisesRegex(g.GovernanceError, 'malformed refresh'): self.run_delivery()
    def test_duplicate_intent_markers_rejected(self):
        self.api.rows[0]['body'] += '\n' + intent()['body']
        with self.assertRaisesRegex(g.GovernanceError, 'ambiguous refresh'): self.run_delivery()
    def test_invalid_receipt_shapes_rejected(self):
        self.run_delivery()
        row = self.api.rows[0]
        good = d.RECEIPT.findall(row['body'])[0]
        for update in ({'head':'c'*40}, {'intent':True}, {'floor':True}, {'command':'ignore'},
                       {'state':'done'}, {'delivered':0}, {'floor':999}, {'extra':'x'}):
            changed=json.loads(good); changed.update(update)
            with self.subTest(update=update), self.assertRaises(g.GovernanceError):
                d.receipt_for(row['body'].replace(good,json.dumps(changed)),10,HEAD,'rebase')
    def test_malformed_or_duplicate_receipt_rejected(self):
        for suffix in ('<!-- dependency-refresh-delivery:v1:bad -->', '<!-- dependency-refresh-delivery:v1:{bad} -->'):
            with self.assertRaises(g.GovernanceError): d.receipt_for(intent()['body']+'\n'+suffix,10,HEAD,'rebase')
        self.run_delivery(); body = self.api.rows[0]['body']
        with self.assertRaises(g.GovernanceError): d.receipt_for(body+'\n'+d.RECEIPT.search(body)[0],10,HEAD,'rebase')
    def test_foreign_closed_wrong_base_or_non_bot_pr_never_delivers(self):
        changes = [lambda p:p.update(state='closed'), lambda p:p['head']['repo'].update(full_name='other/repo'),
                   lambda p:p['base'].update(ref='other'), lambda p:p.update(user={'login':'other','id':1})]
        for change in changes:
            self.api=API(); change(self.api.pull)
            with self.assertRaises(g.GovernanceError): self.run_delivery()
            self.assertFalse(self.api.posts)
    def test_untrusted_execution_context_refused_before_api(self):
        for event, ref in (('pull_request','refs/heads/main'), ('pull_request_target','refs/heads/main'), ('push','refs/heads/other')):
            with patch.dict(os.environ, {'GITHUB_EVENT_NAME':event,'GITHUB_REF':ref}), self.assertRaises(g.GovernanceError):
                d.main()


class IntegrationTests(unittest.TestCase):
    def test_real_workflow_calls_delivery_after_governance_in_trusted_job_only(self):
        from pathlib import Path
        workflow = (Path(__file__).resolve().parents[1] / 'workflows/dependency-governance.yml').read_text()
        untrusted, trusted = workflow.split('  govern:\n', 1)
        self.assertIn("github.event_name != 'pull_request'", trusted)
        self.assertIn('        run: |\n          python .github/scripts/dependency_governance.py\n          python .github/scripts/dependabot_refresh_delivery.py', trusted)
        self.assertIn('DEPENDABOT_OWNER_TOKEN: ${{ secrets.DEPENDABOT_OWNER_TOKEN }}', trusted)
        self.assertNotIn('secrets.', untrusted)
        self.assertIn('dependabot_refresh_delivery_selfcheck.py', untrusted)
        self.assertIn('.github/scripts/dependabot_refresh_delivery.py', CONFIG['manualReviewPaths'])

    def test_failed_receipt_write_never_sends_command(self):
        api = API()
        with patch.object(api, 'patch', side_effect=g.GovernanceError('unavailable')):
            with self.assertRaises(g.GovernanceError): d.deliver(api, api, api.assessment(), CONFIG)
        self.assertFalse(api.posts)

    def test_unconfirmed_receipt_write_never_sends_command(self):
        api = API()
        with patch.object(api, 'patch', return_value=None):
            with self.assertRaisesRegex(g.GovernanceError, 'PATCH was not confirmed'):
                d.deliver(api, api, api.assessment(), CONFIG)
        self.assertFalse(api.posts)

    def test_wrong_owner_token_identity_never_mutates(self):
        api = API(); original = api.get
        with patch.object(api, 'get', side_effect=lambda path: {'login':'attacker', 'id':1} if path == 'https://api.github.com/user' else original(path)):
            with self.assertRaises(g.GovernanceError): d.deliver(api, api, api.assessment(), CONFIG)
        self.assertFalse(api.posts or api.patches)

    def test_incomplete_comment_inventory_never_mutates(self):
        api = API()
        with patch.object(api, 'paginate', side_effect=g.GovernanceError('pagination safety limit')):
            with self.assertRaises(g.GovernanceError): d.deliver(api, api, api.assessment(), CONFIG)
        self.assertFalse(api.posts or api.patches)

    def test_candidate_qualified_without_stale_reason_never_gets_refresh(self):
        api = API(); assessment = api.assessment()
        assessment.provenance['reasons'] = []
        self.assertEqual(d.deliver(api, api, assessment, CONFIG)['decision'], 'not-a-qualified-refresh-subject')
        self.assertFalse(api.posts or api.patches)

    def test_remote_command_mutation_is_never_accepted(self):
        api = API(); original = api.post
        def corrupt(path, payload):
            result = original(path, payload)
            api.rows[-1]['body'] += '\nAudit text must not be here'
            return result
        with patch.object(api, 'post', side_effect=corrupt), self.assertRaisesRegex(g.GovernanceError, 'readback failed'):
            d.deliver(api, api, api.assessment(), CONFIG)
        self.assertEqual(len(api.posts), 1)
        with self.assertRaisesRegex(g.GovernanceError, 'refusing automatic replay'):
            d.deliver(api, api, api.assessment(), CONFIG)
        self.assertEqual(len(api.posts), 1)

    def test_concurrent_intent_edit_is_not_overwritten(self):
        api = API(); original = api.get
        def edited(path):
            row = original(path)
            if path.startswith('/issues/comments/'):
                row['body'] += '\nOwner edit'
            return row
        with patch.object(api, 'get', side_effect=edited), self.assertRaisesRegex(g.GovernanceError, 'intent changed'):
            d.deliver(api, api, api.assessment(), CONFIG)
        self.assertFalse(api.posts or api.patches)


if __name__ == '__main__':
    unittest.main(verbosity=2)
