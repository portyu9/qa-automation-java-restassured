"""Incident reconciliation must cover bot-dispatched scans without stale-head writes."""
from __future__ import annotations

import unittest
from validate_security_stack import SECURITY_WORKFLOW, security_incident_contract_errors

CONDITION = "always() && (github.event_name == 'schedule' || github.event_name == 'push' || (github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'))"
FIXTURE = f'''  security-incident:
    if: {CONDITION}
    needs: [security-gate]
    permissions:
      contents: read
      issues: write
    steps:
      - name: Reconcile
        with:
          script: |
            const main = await github.rest.git.getRef({{ owner, repo, ref: 'heads/main' }});
            if (main.data.object.sha !== context.sha) {{
              return;
            }}
            const failure = process.env.GATE_RESULT !== 'success';
'''


class SecurityIncidentContractTests(unittest.TestCase):
    def test_guarded_dispatch_is_accepted(self) -> None:
        self.assertEqual(security_incident_contract_errors(FIXTURE), [])

    def test_repository_retains_current_main_dispatch_contract(self) -> None:
        self.assertEqual(security_incident_contract_errors(SECURITY_WORKFLOW.read_text()), [])

    def test_missing_or_duplicate_incident_job_fails(self) -> None:
        for text in ("", FIXTURE + FIXTURE):
            self.assertTrue(security_incident_contract_errors(text))

    def test_push_and_schedule_only_is_not_sufficient(self) -> None:
        text = FIXTURE.replace(CONDITION, "always() && (github.event_name == 'schedule' || github.event_name == 'push')")
        self.assertTrue(security_incident_contract_errors(text))

    def test_dispatch_on_arbitrary_ref_is_forbidden(self) -> None:
        text = FIXTURE.replace(" && github.ref == 'refs/heads/main'", "")
        self.assertTrue(security_incident_contract_errors(text))

    def test_stale_sha_and_failure_authority_guards_are_required(self) -> None:
        for token in ("if (main.data.object.sha !== context.sha)", "ref: 'heads/main'", "const failure = process.env.GATE_RESULT !== 'success';"):
            self.assertTrue(security_incident_contract_errors(FIXTURE.replace(token, "")))

    def test_gate_dependency_and_issue_permissions_are_required(self) -> None:
        for token in ("needs: [security-gate]", "issues: write"):
            self.assertTrue(security_incident_contract_errors(FIXTURE.replace(token, "")))


if __name__ == "__main__":
    unittest.main()
