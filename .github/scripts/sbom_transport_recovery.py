"""Prove a pre-scan Maven transport failure without reclassifying security findings."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from run_maven_with_retries import retryable_central_429

PRIMARY = "Generate CycloneDX SBOM including test dependencies"
VALIDATE = "Validate test-scope SBOM evidence"
SCAN = "Scan test-scope SBOM for HIGH/CRITICAL vulnerabilities"
EVIDENCE = "Require Maven vulnerability evidence"
UPLOAD = "Upload Maven dependency security evidence"
TIMESTAMP = re.compile(r"^\ufeff?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s(.*)$")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def step_group(logs: str, step: dict[str, Any], header: str, identity: str = "") -> str | None:
    """Bind a unique command group to the API step's second-resolution interval.

    GitHub rounds step boundaries to whole seconds; adding an exclusive second
    retains final errors, while command groups prevent borrowing adjacent steps.
    """
    try:
        start = datetime.fromisoformat(step["started_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(step["completed_at"].replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None or end < start:
            return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    blocks: list[list[tuple[datetime, str]]] = []
    current: list[tuple[datetime, str]] = []
    for raw in logs.splitlines():
        match = TIMESTAMP.fullmatch(raw)
        if not match:
            if current:
                return None
            continue
        try:
            timestamp = datetime.fromisoformat(match[1].replace("Z", "+00:00"))
        except ValueError:
            return None
        text = ANSI.sub("", match[2])
        if text.startswith("##[group]Run ") or text == "Post job cleanup.":
            if current:
                blocks.append(current)
            current = []
        if text.startswith("##[group]Run ") or current:
            current.append((timestamp, text))
    if current:
        blocks.append(current)
    candidates = []
    for block in blocks:
        body = "\n".join(text for _, text in block)
        if not block[0][1].startswith("##[group]" + header) or identity not in body:
            continue
        if all(start <= timestamp < end + timedelta(seconds=1) for timestamp, _ in block):
            candidates.append(body)
    return candidates[0] if len(candidates) == 1 else None


def classify_sbom_transport_failure(job: dict[str, Any], logs: str) -> dict[str, Any] | None:
    """The caller must also prove bot provenance, workflow identity and the retry cap."""
    steps = job.get("steps") or []
    failed = [step for step in steps if step.get("conclusion") == "failure"]
    if not any(step.get("name") == PRIMARY for step in failed):
        return None

    def reject(reason: str) -> dict[str, Any]:
        return {"transient": False, "reason": reason, "signatures": [], "failedStep": PRIMARY}

    if job.get("name") != "Maven dependency vulnerabilities" or job.get("conclusion") != "failure":
        return reject("SBOM transport recovery requires the exact failed governed job")
    by_name: dict[str, list[dict[str, Any]]] = {}
    for step in steps:
        by_name.setdefault(str(step.get("name") or ""), []).append(step)
    ordered = (PRIMARY, VALIDATE, SCAN, EVIDENCE, UPLOAD)
    if any(len(by_name.get(name, [])) != 1 for name in ordered):
        return reject("SBOM pipeline steps are missing or ambiguous")
    pipeline = [by_name[name][0] for name in ordered]
    numbers = [step.get("number") for step in pipeline]
    if any(type(number) is not int for number in numbers) or numbers != sorted(set(numbers)):
        return reject("SBOM step ordering is not authoritative")
    if {step.get("name") for step in failed} != {PRIMARY, EVIDENCE, UPLOAD}:
        return reject("SBOM job does not have exactly the expected absent-evidence failure cascade")
    if any(step.get("conclusion") not in {"failure", "success", "skipped"} for step in steps):
        return reject("SBOM job has an ambiguous step outcome")
    if any(by_name[name][0].get("conclusion") != "skipped" for name in (VALIDATE, SCAN)):
        return reject("SBOM validation and vulnerability scan must both be skipped, never failed")
    window = step_group(logs, pipeline[0], "Run python3 .github/scripts/run_maven_sbom_with_retries.py")
    if not window or not retryable_central_429(window):
        return reject("SBOM generation lacks exclusive step-attributed Central artifact 429 evidence")
    runner_errors = [line for line in window.splitlines() if "##[error]" in line]
    allowed_errors = {"##[error]Maven failed without another authorized Central 429 retry", "##[error]Process completed with exit code 1."}
    if any(line not in allowed_errors for line in runner_errors):
        return reject("SBOM generation contains an unexplained runner error")
    markers = (
        "Maven Central artifact HTTP 429; attempt 1/3, backoff 15s",
        "Maven Central artifact HTTP 429; attempt 2/3, backoff 30s",
        "Maven failed without another authorized Central 429 retry",
    )
    if any(window.count(marker) != 1 for marker in markers):
        return reject("SBOM generation did not prove exhaustion of the bounded local retry budget")
    evidence = step_group(logs, pipeline[3], "Run set -euo pipefail", 'report="reports/security/maven/trivy-sbom.json"')
    upload = step_group(logs, pipeline[4], "Run actions/upload-artifact@", "path: reports/security/maven/")
    missing = "Trivy did not produce Maven SBOM vulnerability evidence"
    absent = "No files were found with the provided path: reports/security/maven/. No artifacts will be uploaded."
    if not evidence or missing not in evidence.splitlines() or not upload or "##[error]" + absent not in upload.splitlines():
        return reject("secondary failures do not prove absent SBOM evidence")
    for body, allowed in ((evidence, "Process completed with exit code 1."), (upload, absent)):
        fatal = [line for line in body.splitlines() if "##[error]" in line or "[ERROR]" in line]
        if not fatal or any(line != "##[error]" + allowed for line in fatal):
            return reject("secondary failure includes an independent or unexplained fatal error")
    return {
        "transient": True,
        "reason": "exhausted Central artifact throttling before scanning; only missing-evidence cascades failed",
        "signatures": ["maven-central-artifact-429-exhausted"],
        "failedStep": PRIMARY,
    }
