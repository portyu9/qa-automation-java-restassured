"""Classify exhausted Central throttling in governed Maven lifecycle jobs only."""
from __future__ import annotations

from typing import Any

from run_maven_with_retries import retryable_central_429
from sbom_transport_recovery import step_group

FULL = "Run full lifecycle including local HTTP and PostgreSQL integration contracts"
FAST = "Fast API and framework tests against repository-owned WireMock fixtures"
SCOPE = {
    "Java 25 current-LTS full verify": (FULL, "Validate semantic Surefire and Failsafe evidence", "verify"),
    "Java 17 minimum-runtime full verify": (FULL, "Validate semantic Surefire and Failsafe evidence", "verify"),
    "Java 17 fast compatibility": (FAST, "Validate semantic Surefire evidence", "-Pfast test"),
    "Java 21 fast compatibility": (FAST, "Validate semantic Surefire evidence", "-Pfast test"),
}
MARKERS = (
    "Maven Central artifact HTTP 429; attempt 1/3, backoff 15s",
    "Maven Central artifact HTTP 429; attempt 2/3, backoff 30s",
    "Maven failed without another authorized Central 429 retry",
)


def classify_maven_lifecycle_failure(job: dict[str, Any], logs: str) -> dict[str, Any] | None:
    """Never turn test, compiler, scanner, checksum or mixed failures into retries.

    The caller retains exact bot/head/workflow binding and the two-attempt cap.
    Only one failed Maven command group may supply exclusive artifact-429 proof.
    """
    scope = SCOPE.get(job.get("name"))
    if scope is None:
        return None
    primary, evidence, command = scope
    steps = job.get("steps")
    if not isinstance(steps, list):
        return None
    failed = [step for step in steps if isinstance(step, dict) and step.get("conclusion") == "failure"]
    if not any(step.get("name") == primary for step in failed):
        return None

    def reject(reason: str) -> dict[str, Any]:
        return {"transient": False, "reason": reason, "signatures": [], "failedStep": primary}

    if job.get("status") != "completed" or job.get("conclusion") != "failure":
        return reject("Maven lifecycle job is not a terminal failure")
    if (len(failed) != 1 or any(not isinstance(step, dict) or step.get("status") != "completed"
                             or step.get("conclusion") not in {"success", "failure", "skipped"}
                             for step in steps)):
        return reject("Maven lifecycle has an independent or ambiguous failure")
    by_name = {name: [step for step in steps if step.get("name") == name] for name in (primary, evidence)}
    if any(len(matches) != 1 for matches in by_name.values()):
        return reject("Maven lifecycle evidence steps are missing or ambiguous")
    execution, validation = by_name[primary][0], by_name[evidence][0]
    if (type(execution.get("number")) is not int or type(validation.get("number")) is not int
            or not 0 < execution["number"] < validation["number"]
            or validation.get("conclusion") != "skipped"):
        return reject("Maven evidence validation was not strictly subsequent and skipped")
    header = "Run python3 .github/scripts/run_maven_with_retries.py ./mvnw -B -ntp " + command
    window = step_group(logs, execution, header)
    if not window or window.splitlines()[0] != "##[group]" + header:
        return reject("Maven lifecycle lacks one exact timestamp-bound command group")
    if not retryable_central_429(window):
        return reject("Maven lifecycle lacks exclusive Central artifact HTTP429 proof")
    if any(window.count(marker) != 1 for marker in MARKERS):
        return reject("Maven lifecycle did not exhaust the bounded local retry budget")
    errors = [line for line in window.splitlines() if "##[error]" in line]
    if sorted(errors) != sorted([
        "##[error]Maven failed without another authorized Central 429 retry",
        "##[error]Process completed with exit code 1.",
    ]):
        return reject("Maven lifecycle contains an unexplained runner failure")
    return {"transient": True,
            "reason": "exclusive exhausted Central artifact throttling in exact lifecycle step",
            "signatures": ["maven-central-lifecycle-429-exhausted"], "failedStep": primary}
