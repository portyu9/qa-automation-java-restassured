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


if __name__ == "__main__":
    unittest.main()
