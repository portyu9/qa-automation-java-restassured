"""Positive and adversarial contracts for Maven test-scope security evidence."""
from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from validate_maven_sbom import EvidenceError, expected_jackson_version, validate_maven_sbom


def pom(*, version: str = "2.23.0", scope: str = "import") -> ET.Element:
    return ET.fromstring(
        '<project xmlns="http://maven.apache.org/POM/4.0.0">'
        f'<properties><jackson.version>{version}</jackson.version></properties>'
        '<dependencyManagement><dependencies><dependency>'
        '<groupId>com.fasterxml.jackson</groupId><artifactId>jackson-bom</artifactId>'
        f'<version>${{jackson.version}}</version><type>pom</type><scope>{scope}</scope>'
        '</dependency></dependencies></dependencyManagement></project>'
    )


def component(group: str, name: str, version: str = "1.0.0") -> dict[str, str]:
    return {
        "group": group,
        "name": name,
        "version": version,
        "purl": f"pkg:maven/{group}/{name}@{version}?type=jar",
    }


def fixture(*, legacy_jackson: bool = False) -> dict:
    components = [
        component("io.rest-assured", "rest-assured", "7.0.0"),
        component("org.junit.jupiter", "junit-jupiter"),
        component("org.testcontainers", "testcontainers-postgresql"),
        component("org.postgresql", "postgresql"),
        component("com.fasterxml.jackson.core", "jackson-annotations", "2.23"),
    ] + [component("example.test", f"extra-{i}") for i in range(7)]
    if legacy_jackson:
        components.extend(
            [
                component("com.fasterxml.jackson.core", "jackson-core", "2.23.0"),
                component("com.fasterxml.jackson.core", "jackson-databind", "2.23.0"),
            ]
        )
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "components": components}


class MavenSbomContractTests(unittest.TestCase):
    def test_restassured_7_without_jackson_core_or_databind_is_scanned(self) -> None:
        self.assertEqual(expected_jackson_version(pom()), "2.23.0")
        validate_maven_sbom(fixture(), jackson_version="2.23.0")

    def test_legacy_graph_with_jackson_core_and_databind_remains_valid(self) -> None:
        validate_maven_sbom(fixture(legacy_jackson=True), jackson_version="2.23.0")

    def test_missing_or_malformed_components_fail_closed(self) -> None:
        for missing in ("rest-assured", "junit-jupiter", "testcontainers-postgresql", "postgresql"):
            with self.subTest(missing=missing), self.assertRaises(EvidenceError):
                data = fixture()
                data["components"] = [x for x in data["components"] if x["name"] != missing]
                validate_maven_sbom(data, jackson_version="2.23.0")
        with self.assertRaises(EvidenceError):
            validate_maven_sbom({"bomFormat": "CycloneDX", "components": []}, jackson_version="2.23.0")

    def test_mismatched_jackson_annotations_and_runtime_are_rejected(self) -> None:
        for name, version in (("jackson-annotations", "2.11.0"), ("jackson-core", "2.11.0"), ("jackson-databind", "2.11.0")):
            with self.subTest(name=name), self.assertRaises(EvidenceError):
                data = fixture(legacy_jackson=True)
                for x in data["components"]:
                    if x["name"] == name:
                        x["version"] = version
                        x["purl"] = f"pkg:maven/com.fasterxml.jackson.core/{name}@{version}?type=jar"
                validate_maven_sbom(data, jackson_version="2.23.0")

    def test_missing_jackson_family_rejected(self) -> None:
        data = fixture()
        data["components"] = [x for x in data["components"] if x["group"] != "com.fasterxml.jackson.core"]
        with self.assertRaises(EvidenceError):
            validate_maven_sbom(data, jackson_version="2.23.0")

    def test_bom_identity_mismatch_rejected(self) -> None:
        data = fixture()
        data["components"][0]["purl"] = "pkg:maven/evil/rest-assured@7.0.0"
        with self.assertRaises(EvidenceError):
            validate_maven_sbom(data, jackson_version="2.23.0")

    def test_legacy_testcontainers_artifact_rejected(self) -> None:
        data = fixture()
        data["components"].append(component("org.testcontainers", "postgresql"))
        with self.assertRaises(EvidenceError):
            validate_maven_sbom(data, jackson_version="2.23.0")

    def test_pom_import_authority_and_strict_version(self) -> None:
        for scope in ("test", "runtime", ""):
            with self.subTest(scope=scope), self.assertRaises(EvidenceError):
                expected_jackson_version(pom(scope=scope))
        for version in ("2.23", "2.23.0-SNAPSHOT", "${jackson.old}"):
            with self.subTest(version=version), self.assertRaises(EvidenceError):
                expected_jackson_version(pom(version=version))


class MavenCentralRetryContractTests(unittest.TestCase):
    """Only bounded real HTTP 429 evidence permits retries; never reuse prior SBOMs."""

    def run_fixture(self, mode: str, *, stale: bool = False) -> tuple[int, int, bool]:
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock, call, patch

        from run_maven_sbom_with_retries import run

        with tempfile.TemporaryDirectory(prefix="maven-sbom-retry-") as directory:
            root = Path(directory)
            wrapper = root / "mvnw"
            wrapper.write_text(
                """#!/bin/sh
set -eu
count=$(cat count 2>/dev/null || printf '0')
count=$((count + 1))
printf '%s' "$count" > count
case '__MODE__' in
  transient) if [ "$count" -eq 1 ]; then echo '[ERROR] Could not transfer artifact x:pom:1 from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 429'; exit 1; fi;;
  persistent) echo '[ERROR] Could not transfer artifact x:pom:1 from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 429'; exit 1;;
  warning) echo '[WARNING] status 429'; echo '[ERROR] unrelated failure'; exit 1;;
  mixed) echo '[ERROR] Could not transfer artifact x:pom:1 from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 429'; echo '[ERROR] checksum mismatch'; exit 1;;
  permanent) echo 'BUILD FAILURE: malformed pom'; exit 1;;
  empty) exit 0;;
esac
mkdir -p reports/security/maven
printf '{"bomFormat":"CycloneDX"}' > reports/security/maven/security-bom.json
""".replace("__MODE__", mode),
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
            bom = root / "reports/security/maven/security-bom.json"
            bom.parent.mkdir(parents=True)
            if stale:
                bom.write_text("previous run", encoding="utf-8")
            # Replace only this module's clock reference. Patching time.sleep
            # mutates the shared stdlib module and counts subprocess timeout
            # polling as Maven backoff, making a security contract flaky.
            clock = SimpleNamespace(sleep=Mock())
            with patch("run_maven_with_retries.time", clock):
                result = run(root)
            expected_delays = {
                "transient": [call(15)],
                "persistent": [call(15), call(30)],
            }.get(mode, [])
            self.assertEqual(clock.sleep.call_args_list, expected_delays)
            return result, int((root / "count").read_text()), bom.is_file()

    def test_process_waits_do_not_contaminate_backoff_assertions(self) -> None:
        import subprocess
        import time
        from unittest.mock import patch

        real_run = subprocess.run
        real_sleep = time.sleep

        def run_with_process_wait(*args, **kwargs):
            # Deterministically exercise a sleep outside the retry module.
            # The original global time.sleep patch fails this identity check.
            self.assertIs(time.sleep, real_sleep)
            time.sleep(0)
            return real_run(*args, **kwargs)

        with patch("run_maven_with_retries.subprocess.run", side_effect=run_with_process_wait):
            self.assertEqual(self.run_fixture("persistent"), (1, 3, False))
            self.assertEqual(self.run_fixture("permanent"), (1, 1, False))

    def test_rate_limit_retries_once_and_recovers(self) -> None:
        self.assertEqual(self.run_fixture("transient"), (0, 2, True))

    def test_persistent_rate_limit_fails_after_three_attempts(self) -> None:
        self.assertEqual(self.run_fixture("persistent"), (1, 3, False))

    def test_non_rate_limit_failure_never_retries(self) -> None:
        self.assertEqual(self.run_fixture("permanent"), (1, 1, False))

    def test_warning_only_rate_limit_does_not_authorize_retry(self) -> None:
        self.assertEqual(self.run_fixture("warning"), (1, 1, False))

    def test_mixed_integrity_failure_never_retries(self) -> None:
        self.assertEqual(self.run_fixture("mixed"), (1, 1, False))

    def test_no_output_does_not_reuse_previous_sbom(self) -> None:
        self.assertEqual(self.run_fixture("empty", stale=True), (1, 1, False))



if __name__ == "__main__":
    unittest.main()
