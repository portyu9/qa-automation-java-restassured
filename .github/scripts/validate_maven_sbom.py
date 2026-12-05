"""Fail-closed test-scope CycloneDX evidence and imported Jackson BOM validation.

Validate resolved artifacts, not a hardcoded list of Jackson modules: REST Assured
releases may stop resolving an optional module. The vulnerability scanner must
still inspect the complete generated SBOM rather than an invented dependency.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

MAVEN_NAMESPACE = {"m": "http://maven.apache.org/POM/4.0.0"}
REQUIRED_COMPONENTS = frozenset(
    {
        ("io.rest-assured", "rest-assured"),
        ("org.junit.jupiter", "junit-jupiter"),
        ("org.testcontainers", "testcontainers-postgresql"),
        ("org.postgresql", "postgresql"),
    }
)
LEGACY_TESTCONTAINERS_COMPONENT = ("org.testcontainers", "postgresql")
JACKSON_GROUP = "com.fasterxml.jackson.core"
_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")


class EvidenceError(ValueError):
    """Scanner evidence is missing, inconsistent or untrusted."""


def expected_jackson_version(pom: ET.Element) -> str:
    version = pom.findtext("m:properties/m:jackson.version", namespaces=MAVEN_NAMESPACE)
    if not isinstance(version, str) or not _VERSION_PATTERN.fullmatch(version.strip()):
        raise EvidenceError("pom.xml must specify a strict numeric jackson.version")
    version = version.strip()
    managed = pom.findall("m:dependencyManagement/m:dependencies/m:dependency", MAVEN_NAMESPACE)
    imports = [
        dependency
        for dependency in managed
        if dependency.findtext("m:groupId", namespaces=MAVEN_NAMESPACE) == "com.fasterxml.jackson"
        and dependency.findtext("m:artifactId", namespaces=MAVEN_NAMESPACE) == "jackson-bom"
    ]
    if len(imports) != 1:
        raise EvidenceError("pom.xml must import exactly one Jackson BOM")
    imported = imports[0]
    for tag, expected in (
        ("version", "${jackson.version}"),
        ("scope", "import"),
        ("type", "pom"),
    ):
        if imported.findtext(f"m:{tag}", namespaces=MAVEN_NAMESPACE) != expected:
            raise EvidenceError(f"Jackson BOM must bind {tag} to {expected}")
    return version


def validate_maven_sbom(bom: Any, *, jackson_version: str) -> None:
    if not isinstance(bom, dict) or bom.get("bomFormat") != "CycloneDX":
        raise EvidenceError("expected CycloneDX SBOM JSON object")
    components = bom.get("components")
    if not isinstance(components, list) or len(components) <= 10:
        raise EvidenceError("SBOM lacks complete Maven test-dependency coverage")

    identities: set[tuple[str, str]] = set()
    jackson_modules = 0
    jackson_annotation_version = ".".join(jackson_version.split(".")[:2])
    for component in components:
        if not isinstance(component, dict):
            raise EvidenceError("SBOM components must be typed JSON objects")
        group, name, version, purl = (
            component.get("group"), component.get("name"),
            component.get("version"), component.get("purl"),
        )
        if not all(isinstance(v, str) and v for v in (group, name, version, purl)):
            raise EvidenceError("SBOM components must have group/name/version/PURL")
        if purl.split("?", 1)[0] != f"pkg:maven/{group}/{name}@{version}":
            raise EvidenceError(f"SBOM component identity/PURL mismatch: {group}:{name}")
        identities.add((group, name))
        if group == JACKSON_GROUP:
            jackson_modules += 1
            allowed = {jackson_version}
            if name == "jackson-annotations":
                # Jackson annotations is published with major.minor while the
                # Jackson BOM and runtime jars use major.minor.patch.
                allowed.add(jackson_annotation_version)
            if version not in allowed:
                raise EvidenceError(
                    f"Jackson BOM mismatch for {group}:{name}: "
                    f"installed {version}, expected {sorted(allowed)}"
                )
    missing = REQUIRED_COMPONENTS - identities
    if missing:
        raise EvidenceError(f"SBOM is missing required test components: {sorted(missing)}")
    if LEGACY_TESTCONTAINERS_COMPONENT in identities:
        raise EvidenceError("SBOM contains legacy Testcontainers PostgreSQL artifact")
    if jackson_modules == 0:
        raise EvidenceError("SBOM has no imported Jackson BOM family components")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sbom", type=Path)
    parser.add_argument("pom", type=Path)
    args = parser.parse_args()
    try:
        pom = ET.parse(args.pom).getroot()
        expected = expected_jackson_version(pom)
        with args.sbom.open(encoding="utf-8") as stream:
            bom = json.load(stream)
        validate_maven_sbom(bom, jackson_version=expected)
    except (OSError, json.JSONDecodeError, ET.ParseError, EvidenceError) as exc:
        print(f"Maven security SBOM evidence rejected: {exc}", file=sys.stderr)
        return 1
    print(f"Verified full Maven test-scope SBOM and Jackson BOM alignment ({expected})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
