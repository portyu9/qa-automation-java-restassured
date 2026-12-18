"""Adversarial proofs for exhausted SBOM download recovery; no network or writes."""
from __future__ import annotations

import unittest
from sbom_transport_recovery import PRIMARY, VALIDATE, SCAN, EVIDENCE, UPLOAD, classify_sbom_transport_failure


def fixture() -> tuple[dict, str]:
    names = (PRIMARY, VALIDATE, SCAN, EVIDENCE, UPLOAD)
    states = ("failure", "skipped", "skipped", "failure", "failure")
    steps = [{"name": name, "number": index + 7, "conclusion": state, "started_at": "2026-12-18T15:39:15Z", "completed_at": "2026-12-18T15:39:15Z"} for index, (name, state) in enumerate(zip(names, states))]
    steps[0]["started_at"] = "2026-12-18T15:36:54Z"
    job = {"id": 123, "name": "Maven dependency vulnerabilities", "conclusion": "failure", "steps": steps}
    lines = (
        "2026-12-18T15:36:54.1000000Z ##[group]Run python3 .github/scripts/run_maven_sbom_with_retries.py",
        "2026-12-18T15:36:54.2000000Z ##[endgroup]",
        "2026-12-18T15:39:15.1000000Z [ERROR] Could not transfer artifact x:pom:1 from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 429",
        "2026-12-18T15:39:15.2000000Z ##[warning]Maven Central artifact HTTP 429; attempt 1/3, backoff 15s",
        "2026-12-18T15:39:15.3000000Z ##[warning]Maven Central artifact HTTP 429; attempt 2/3, backoff 30s",
        "2026-12-18T15:39:15.5000000Z ##[error]Maven failed without another authorized Central 429 retry",
        "2026-12-18T15:39:15.5136108Z ##[error]Process completed with exit code 1.",
        "2026-12-18T15:39:15.5181918Z ##[group]Run set -euo pipefail",
        '2026-12-18T15:39:15.5182604Z \x1b[36;1mreport="reports/security/maven/trivy-sbom.json"\x1b[0m',
        "2026-12-18T15:39:15.5219161Z ##[endgroup]",
        "2026-12-18T15:39:15.5261319Z Trivy did not produce Maven SBOM vulnerability evidence",
        "2026-12-18T15:39:15.5263122Z ##[error]Process completed with exit code 1.",
        "2026-12-18T15:39:15.5319648Z ##[group]Run actions/upload-artifact@" + "a" * 40,
        "2026-12-18T15:39:15.5320627Z   path: reports/security/maven/",
        "2026-12-18T15:39:15.5325372Z ##[endgroup]",
        "2026-12-18T15:39:15.6349620Z ##[error]No files were found with the provided path: reports/security/maven/. No artifacts will be uploaded.",
        "2026-12-18T15:39:15.6548837Z Post job cleanup.",
    )
    return job, "\n".join(lines)


class SbomTransportRecoveryTests(unittest.TestCase):
    def assertRejected(self, job: dict, logs: str) -> None:
        result = classify_sbom_transport_failure(job, logs)
        self.assertFalse(result and result["transient"])

    def test_real_second_resolution_cascade_is_recoverable(self) -> None:
        job, logs = fixture()
        self.assertTrue(classify_sbom_transport_failure(job, logs)["transient"])

    def test_generic_429_and_incomplete_local_budget_are_refused(self) -> None:
        for token in ("from/to central", "attempt 1/3", "attempt 2/3", "Maven failed without another authorized Central 429 retry"):
            job, logs = fixture()
            self.assertRejected(job, logs.replace(token, "missing"))

    def test_functional_integrity_and_unknown_errors_always_win(self) -> None:
        for reason in ("checksum mismatch", "There are test failures", "unknown fatal error"):
            job, logs = fixture()
            logs = logs.replace("2026-12-18T15:39:15.5136108Z", "2026-12-18T15:39:15.5100000Z [ERROR] " + reason + "\n2026-12-18T15:39:15.5136108Z")
            self.assertRejected(job, logs)

    def test_unrelated_runner_error_is_never_reclassified(self) -> None:
        job, logs = fixture()
        logs = logs.replace("2026-12-18T15:39:15.5136108Z", "2026-12-18T15:39:15.5100000Z ##[error]Policy rejected\n2026-12-18T15:39:15.5136108Z")
        self.assertRejected(job, logs)

    def test_actual_security_scan_never_retries(self) -> None:
        for outcome in ("failure", "success", "cancelled", None):
            job, logs = fixture()
            job["steps"][2]["conclusion"] = outcome
            self.assertRejected(job, logs)

    def test_independent_secondary_failures_are_not_hidden(self) -> None:
        for reason in ("HTTP 403 forbidden", "unexpected artifact error"):
            job, logs = fixture()
            logs = logs.replace("2026-12-18T15:39:15.6548837Z", "2026-12-18T15:39:15.6400000Z ##[error]" + reason + "\n2026-12-18T15:39:15.6548837Z")
            self.assertRejected(job, logs)

    def test_exact_job_and_unambiguous_ordered_steps_are_required(self) -> None:
        for mutation in ("name", "duplicate", "missing", "success-evidence", "independent", "order", "no-number", "ambiguous"):
            job, logs = fixture()
            if mutation == "name":
                job["name"] = "other"
            elif mutation == "duplicate":
                job["steps"].append(dict(job["steps"][0]))
            elif mutation == "missing":
                job["steps"].pop()
            elif mutation == "success-evidence":
                job["steps"][3]["conclusion"] = "success"
            elif mutation == "order":
                job["steps"][0]["number"] = 99
            elif mutation == "no-number":
                job["steps"][0].pop("number")
            elif mutation == "ambiguous":
                job["steps"].append({"name": "Other", "conclusion": None})
            else:
                job["steps"].append({"name": "Other", "conclusion": "failure"})
            self.assertRejected(job, logs)

    def test_timestamp_bounds_and_unique_groups_are_required(self) -> None:
        for mutation in ("missing", "reversed", "naive", "out-of-bounds", "duplicate-group", "missing-group", "invalid-line"):
            job, logs = fixture()
            if mutation == "missing":
                job["steps"][0].pop("started_at")
            elif mutation == "reversed":
                job["steps"][0]["completed_at"] = "2026-12-17T15:39:15Z"
            elif mutation == "naive":
                job["steps"][0]["started_at"] = "2026-12-18T15:36:54"
            elif mutation == "out-of-bounds":
                logs = logs.replace("15:39:15.5000000", "15:39:16.5000000")
            elif mutation == "duplicate-group":
                logs = logs + "\n" + logs
            elif mutation == "missing-group":
                logs = logs.replace("##[group]Run python3", "Run python3")
            else:
                logs = logs.replace("2026-12-18T15:39:15.1000000Z", "invalid-timestamp")
            self.assertRejected(job, logs)

    def test_only_actual_missing_evidence_output_counts(self) -> None:
        for token in ("Trivy did not produce Maven SBOM vulnerability evidence", "No files were found with the provided path: reports/security/maven/. No artifacts will be uploaded."):
            job, logs = fixture()
            self.assertRejected(job, logs.replace(token, 'echo "' + token + '"'))

    def test_adjacent_bootstrap_fixture_errors_do_not_authorize_or_block_retry(self) -> None:
        job, logs = fixture()
        prefix = "2026-12-18T15:36:52.0000000Z ##[group]Run bootstrap\n2026-12-18T15:36:52.1000000Z [ERROR] checksum mismatch\n"
        self.assertTrue(classify_sbom_transport_failure(job, prefix + logs)["transient"])
        self.assertRejected(job, prefix + logs.replace("HTTP Status: 429", "HTTP Status: 404"))

    def test_missing_primary_failure_does_not_change_generic_policy(self) -> None:
        job, logs = fixture()
        job["steps"][0]["conclusion"] = "success"
        self.assertIsNone(classify_sbom_transport_failure(job, logs))


if __name__ == "__main__":
    unittest.main()
