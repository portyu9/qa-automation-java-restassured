"""Bounded Maven Central transport recovery, never a test/security retry policy."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Sequence

ATTEMPTS = 3
TIMEOUT_SECONDS = 300
CENTRAL_429 = re.compile(
    r"\[ERROR\].*Could not transfer (?:artifact|metadata)\s.*"
    r"from/to central \(https://repo\.maven\.apache\.org/maven2/?\):\s*"
    r"HTTP Status:\s*429\b", re.IGNORECASE,
)
DETERMINISTIC = re.compile(
    r"(?:There are test failures|There was an error in the forked process|"
    r"COMPILATION (?:ERROR|FAILURE)|Failed to execute goal[^\n]*(?:surefire|failsafe|compiler)|"
    r"Tests run:[^\n]*(?:Failures: [1-9]|Errors: [1-9])|"
    r"checksum (?:validation failed|mismatch|failed)|Could not find artifact|"
    r"Non-resolvable parent POM|Dependency convergence error|"
    r"HTTP Status:\s*(?:400|401|403|404|409|422)\b)", re.IGNORECASE,
)


RESOLUTION_CONTEXT = re.compile(
    r"(?:BUILD FAILURE|Plugin .+ could not be resolved:|"
    r"Could not resolve dependencies for project .+:|"
    r"-> \[Help [0-9]+\]|To see the full stack trace of the errors,.*|"
    r"Re-run Maven using the -X switch.*|For more information about the errors.*|"
    r"\[Help [0-9]+\] https?://[^ ]+(?:PluginResolutionException|DependencyResolutionException))$"
)


# Maven model-building wraps a failed imported BOM before any test can start.
# Admit these exact single-project context lines only when an ERROR-level
# import-POM artifact transfer is independently proven to be Central HTTP 429.
IMPORT_POM_CONTEXT = re.compile(
    r"(?:@|The build could not read 1 project -> \[Help [0-9]+\]|"
    r"The project [A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+ "
    r"\([^\r\n)]+/pom\.xml\) has 1 error|"
    r"\[Help [0-9]+\] https?://cwiki\.apache\.org/confluence/display/MAVEN/"
    r"(?:ProjectBuildingException|UnresolvableModelException))$"
)


def retryable_central_429(output: str) -> bool:
    """Require a terminal artifact-transfer failure, not a prior warning or test log."""
    if DETERMINISTIC.search(output):
        return False
    errors = [line for line in output.splitlines() if "[ERROR]" in line]
    transfers = [line for line in errors if "Could not transfer" in line]
    if not transfers or not all(CENTRAL_429.search(line) for line in transfers):
        return False
    import_pom_transfer = any(
        re.match(r"\[ERROR\]\s+Non-resolvable import POM:", line)
        for line in transfers
    )
    for line in errors:
        if line in transfers:
            continue
        message = line.split("[ERROR]", 1)[1].strip()
        if message and not RESOLUTION_CONTEXT.fullmatch(message):
            if not (import_pom_transfer and IMPORT_POM_CONTEXT.fullmatch(message)):
                return False
    return True


def clear_evidence(root: Path) -> None:
    # No previous attempt may supply passing reports to a later attempt.
    for relative in ("target/surefire-reports", "target/failsafe-reports"):
        path = root / relative
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    (root / "reports/security/maven/security-bom.json").unlink(missing_ok=True)


def run(command: Sequence[str], root: Path) -> int:
    if not command or command[0] != "./mvnw":
        raise ValueError("Only the repository's checksum-verified Maven wrapper may run")
    for attempt in range(1, ATTEMPTS + 1):
        clear_evidence(root)
        try:
            result = subprocess.run(
                command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", check=False, timeout=TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"::error::Maven invocation unavailable or timed out: {exc}")
            return 1
        print(result.stdout, end="", flush=True)
        if result.returncode == 0:
            return 0
        if attempt == ATTEMPTS or not retryable_central_429(result.stdout):
            print("::error::Maven failed without another authorized Central 429 retry")
            return 1
        delay = 15 * attempt
        print(f"::warning::Maven Central artifact HTTP 429; attempt {attempt}/{ATTEMPTS}, backoff {delay}s")
        time.sleep(delay)
    return 1


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:], Path.cwd()))
