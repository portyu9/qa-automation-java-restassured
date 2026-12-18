"""No network calls: positive recovery, deterministic refusal, evidence hygiene."""
from __future__ import annotations

import io
import subprocess
from contextlib import redirect_stdout
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import run_maven_with_retries as recovery

RATE_LIMIT = (
    "[ERROR] BUILD FAILURE\n"
    "[ERROR] Plugin org.apache.maven.plugins:maven-jar-plugin:3.5.1 could not be resolved:\n"
    "[ERROR] The following artifacts could not be resolved: x:pom:1 (absent): Could not transfer artifact x:pom:1 from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 429\n"
)


class MavenRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        # Expected failures are test data, not live GitHub error annotations.
        self.output = io.StringIO()
        context = redirect_stdout(self.output)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def test_actual_terminal_central_429(self) -> None:
        self.assertTrue(recovery.retryable_central_429(RATE_LIMIT))

    def test_warning_is_not_failure_authority(self) -> None:
        self.assertFalse(recovery.retryable_central_429(RATE_LIMIT.replace("[ERROR]", "[WARNING]")))

    def test_other_remote_and_nontransport_errors_are_refused(self) -> None:
        for output in (RATE_LIMIT.replace("repo.maven.apache.org", "attacker.invalid"), RATE_LIMIT.replace("central (", "other ("), RATE_LIMIT.replace("429", "404"), RATE_LIMIT.replace("429", "503"), "HTTP Status: 429", "[ERROR] arbitrary error"):
            with self.subTest(output=output):
                self.assertFalse(recovery.retryable_central_429(output))

    def test_mixed_deterministic_failure_is_not_retried(self) -> None:
        for failure in ("There are test failures", "Tests run: 14, Failures: 1, Errors: 0", "Tests run: 14, Failures: 0, Errors: 1", "COMPILATION ERROR", "checksum validation failed", "checksum mismatch", "Could not find artifact", "Dependency convergence error", "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-failsafe-plugin:verify", "[ERROR] Could not transfer artifact x from/to other (https://example.invalid): HTTP Status: 429"):
            with self.subTest(failure=failure):
                self.assertFalse(recovery.retryable_central_429(RATE_LIMIT + failure))

    def test_unknown_fatal_error_must_not_retry(self) -> None:
        for error in ("security finding", "unexpected exception", "custom test failed"):
            self.assertFalse(recovery.retryable_central_429(RATE_LIMIT + "\n[ERROR] " + error))

    def test_resolution_help_footer_is_not_a_second_failure(self) -> None:
        footer = "\n[ERROR] -> [Help 1]\n[ERROR] \n[ERROR] To see the full stack trace of the errors, re-run Maven with the -e switch.\n[ERROR] Re-run Maven using the -X switch to enable full debug logging.\n[ERROR] For more information about the errors and possible solutions, please read the following articles:\n[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/PluginResolutionException\n"
        self.assertTrue(recovery.retryable_central_429(RATE_LIMIT + footer))

    def test_retries_only_thrice_and_preserves_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(recovery.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, RATE_LIMIT)) as execute, patch.object(recovery.time, "sleep") as sleep:
            command = ("./mvnw", "-B", "-ntp", "verify")
            self.assertEqual(recovery.run(command, Path(directory)), 1)
            self.assertEqual(execute.call_count, 3)
            self.assertEqual([c.args for c in sleep.call_args_list], [(15,), (30,)])
            for call in execute.call_args_list:
                self.assertEqual(call.args[0], command)
                self.assertNotIn("shell", call.kwargs)
                self.assertEqual(call.kwargs["timeout"], 300)

    def test_success_after_transient_failure_has_fresh_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "target/surefire-reports/TEST-stale.xml"
            bom = root / "reports/security/maven/security-bom.json"
            attempts = []
            def invoke(*args, **kwargs):
                self.assertFalse(report.exists())
                self.assertFalse(bom.exists())
                attempts.append(1)
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_text("fresh" if len(attempts) == 2 else "stale")
                bom.parent.mkdir(parents=True, exist_ok=True)
                bom.write_text("{}")
                return subprocess.CompletedProcess([], 1 if len(attempts) == 1 else 0, RATE_LIMIT if len(attempts) == 1 else "success")
            with patch.object(recovery.subprocess, "run", side_effect=invoke), patch.object(recovery.time, "sleep"):
                self.assertEqual(recovery.run(("./mvnw", "verify"), root), 0)
                self.assertEqual(report.read_text(), "fresh")
                self.assertEqual(len(attempts), 2)

    def test_tests_and_timeouts_never_retry(self) -> None:
        for failure in (subprocess.CompletedProcess([], 1, "[ERROR] There are test failures"), OSError("missing"), subprocess.TimeoutExpired("mvnw", 300)):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory, patch.object(recovery.subprocess, "run") as execute, patch.object(recovery.time, "sleep") as sleep:
                if isinstance(failure, Exception):
                    execute.side_effect = failure
                else:
                    execute.return_value = failure
                self.assertEqual(recovery.run(("./mvnw", "verify"), Path(directory)), 1)
                execute.assert_called_once()
                sleep.assert_not_called()

    def test_success_never_retries(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(recovery.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "success")) as execute, patch.object(recovery.time, "sleep") as sleep:
            self.assertEqual(recovery.run(("./mvnw", "verify"), Path(directory)), 0)
            execute.assert_called_once()
            sleep.assert_not_called()

    def test_no_unverified_maven_binary(self) -> None:
        for command in ((), ("mvn", "verify"), ("sh", "-c", "mvn verify")):
            with self.subTest(command=command), self.assertRaises(ValueError):
                recovery.run(command, Path.cwd())


if __name__ == "__main__":
    unittest.main()
