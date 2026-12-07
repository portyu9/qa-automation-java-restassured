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
    """Only bounded real HTTP 429 evidence permits retry; never reuse prior SBOMs."""

    def run_fixture(self, mode: str, *, stale: bool = False) -> tuple[int, int, bool]:
        import os
        import subprocess
        import tempfile
        from pathlib import Path

        runner = Path(__file__).resolve().parent / "run_maven_sbom_with_retries.sh"
        with tempfile.TemporaryDirectory(prefix="maven-sbom-retry-") as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            sleep = bin_dir / "sleep"
            sleep.write_text("#!/bin/sh\\nexit 0\\n".replace("\\\\n", "\\n"), encoding="utf-8")
            sleep.chmod(0o700)
            wrapper = root / "mvnw"
            wrapper.write_text(
                "#!/bin/sh\\n"
                "set -eu\\n"
                "count=$(cat count 2>/dev/null || printf '0')\\n"
                "count=$((count + 1))\\n"
                "printf '%s' \"$count\" > count\\n"
                f"case '{mode}' in\\n"
                "  transient) if [ \"$count\" -eq 1 ]; then echo 'status 429'; exit 1; fi;;\\n"
                "  persistent) echo 'status 429'; exit 1;;\\n"
                "  permanent) echo 'BUILD FAILURE: malformed pom'; exit 1;;\\n"
                "  empty) exit 0;;\\n"
                "esac\\n"
                "mkdir -p reports/security/maven\\n"
                "printf '{\"bomFormat\":\"CycloneDX\"}' > reports/security/maven/security-bom.json\\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
            bom = root / "reports/security/maven/security-bom.json"
            bom.parent.mkdir(parents=True)
            if stale:
                bom.write_text("previous run", encoding="utf-8")
            env = dict(os.environ)
            env["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
            result = subprocess.run(
                ["bash", str(runner)], cwd=root, env=env,
                capture_output=True, text=True, timeout=10, check=False,
            )
            return result.returncode, int((root / "count").read_text()), bom.is_file()

    def test_rate_limit_retries_once_and_recovers(self) -> None:
        self.assertEqual(self.run_fixture("transient"), (0, 2, True))

    def test_persistent_rate_limit_fails_after_three_attempts(self) -> None:
        self.assertEqual(self.run_fixture("persistent"), (1, 3, False))

    def test_non_rate_limit_failure_never_retries(self) -> None:
        self.assertEqual(self.run_fixture("permanent"), (1, 1, False))

    def test_no_output_does_not_reuse_previous_sbom(self) -> None:
        self.assertEqual(self.run_fixture("empty", stale=True), (1, 1, False))



if __name__ == "__main__":
    unittest.main()
