"""Fail-closed Maven SBOM generation with narrowly classified Central recovery."""
from __future__ import annotations

from pathlib import Path
from run_maven_with_retries import run as run_maven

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


def run(root: Path) -> int:
    """Every attempt clears stale evidence; successful Maven must produce a fresh SBOM."""
    result = run_maven(COMMAND, root)
    if result:
        return result
    bom = root / "reports/security/maven/security-bom.json"
    if not bom.is_file() or bom.stat().st_size == 0:
        print("::error::Successful Maven invocation produced no SBOM")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run(Path.cwd()))
