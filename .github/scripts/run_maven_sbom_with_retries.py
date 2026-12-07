"""Fail closed on Maven Central outages while retaining exact SBOM scan scope."""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

COMMAND = (
    "./mvnw",
    "-B",
    "-ntp",
    "org.cyclonedx:cyclonedx-maven-plugin:makeAggregateBom",
    "-DincludeTestScope=true",
    "-DoutputFormat=json",
    "-DoutputName=security-bom",
    "-DoutputDirectory=reports/security/maven",
    "-Dcyclonedx.skipAttach=true",
)
HTTP_429 = re.compile(r"(?:status 429|HTTP[/ ]429|429 Too Many Requests)", re.IGNORECASE)
ATTEMPTS = 3
TIMEOUT_SECONDS = 300


def run(root: Path) -> int:
    """Only retry an attributable remote HTTP 429; never use stale generated evidence."""
    bom = root / "reports/security/maven/security-bom.json"
    bom.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, ATTEMPTS + 1):
        bom.unlink(missing_ok=True)
        try:
            result = subprocess.run(
                COMMAND,
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                check=False,
                timeout=TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"::error::Maven SBOM invocation unavailable or timed out: {exc}")
            return 1
        print(result.stdout, end="", flush=True)
        if result.returncode == 0:
            if not bom.is_file() or bom.stat().st_size == 0:
                print("::error::Successful Maven invocation produced no SBOM")
                return 1
            return 0
        if attempt == ATTEMPTS or not HTTP_429.search(result.stdout):
            print("::error::SBOM Maven invocation failed without another authorized 429 retry")
            return 1
        delay = attempt * 15
        print(f"::warning::Maven Central HTTP 429 on attempt {attempt}; retry after {delay}s")
        time.sleep(delay)
    return 1


if __name__ == "__main__":
    raise SystemExit(run(Path.cwd()))
