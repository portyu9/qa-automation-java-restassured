"""Adversarial regression tests for the bounded Docker dependency lane."""
from __future__ import annotations

import unittest
from docker_dependency_policy import DOCKERFILE_PATH, parse_builder, validate_docker_semantic_change


class DockerPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.before = self.image("1.26.12", "a") + "\nRUN immutable-command\nUSER postgres\n"
        self.after = self.image("1.26.13", "b") + "\nRUN immutable-command\nUSER postgres\n"
        self.files = [{"filename": DOCKERFILE_PATH, "status": "modified"}]
        self.metadata = [{"name": "golang", "version": "1.26.13-alpine3.24", "updateType": "version-update:semver-patch"}]

    @staticmethod
    def image(version: str, digest: str) -> str:
        return f"FROM golang:{version}-alpine3.24@sha256:{digest * 64} AS gosu-builder"

    def assess(self) -> dict:
        return validate_docker_semantic_change(self.files, self.before, self.after, self.metadata)

    def test_forward_patch(self) -> None:
        self.assertTrue(self.assess()["eligible"])

    def test_forward_minor(self) -> None:
        self.after = self.after.replace("1.26.13", "1.27.5")
        self.metadata[0].update(version="1.27.5-alpine3.24", updateType="version-update:semver-minor")
        self.assertTrue(self.assess()["eligible"])

    def test_same_tag_digest_refresh(self) -> None:
        self.after = self.after.replace("1.26.13", "1.26.12")
        self.metadata[0]["version"] = "1.26.12-alpine3.24"
        self.assertTrue(self.assess()["eligible"])

    def test_full_reference_signed_metadata(self) -> None:
        self.metadata[0]["version"] += "@sha256:" + "b" * 64
        self.assertTrue(self.assess()["eligible"])

    def test_security_update(self) -> None:
        self.metadata[0]["updateType"] = "security-update:semver-patch"
        self.assertTrue(self.assess()["eligible"])

    def test_no_downgrade(self) -> None:
        self.before, self.after = self.after, self.before
        self.metadata[0]["version"] = "1.26.12-alpine3.24"
        self.assertFalse(self.assess()["eligible"])

    def test_no_reused_digest(self) -> None:
        self.after = self.after.replace("b" * 64, "a" * 64)
        self.assertFalse(self.assess()["eligible"])

    def test_metadata_must_be_exact(self) -> None:
        for value in ([], self.metadata * 2, [{"name": "postgres"}], [{**self.metadata[0], "version": "1.26.99-alpine3.24"}], [{**self.metadata[0], "updateType": "version-update:semver-major"}]):
            with self.subTest(value=value):
                self.assertFalse(validate_docker_semantic_change(self.files, self.before, self.after, value)["eligible"])

    def test_reject_every_non_builder_change(self) -> None:
        for change in ("RUN curl attacker\n", "USER root\n", "# extra comment\n", "\n"):
            with self.subTest(change=change):
                self.assertFalse(validate_docker_semantic_change(self.files, self.before, self.after + change, self.metadata)["eligible"])

    def test_path_and_file_status_boundary(self) -> None:
        for files in ([], self.files * 2, [{"filename": "Dockerfile", "status": "modified"}], [{"filename": DOCKERFILE_PATH, "status": "added"}], [{"filename": DOCKERFILE_PATH, "status": "renamed"}], [{"filename": DOCKERFILE_PATH}], [{**self.files[0], "previous_filename": "Dockerfile"}]):
            with self.subTest(files=files):
                self.assertFalse(validate_docker_semantic_change(files, self.before, self.after, self.metadata)["eligible"])

    def test_unapproved_references(self) -> None:
        line = self.image("1.26.13", "b")
        for bad in (line.replace("golang:", "attacker/golang:"), line.replace("alpine3.24", "alpine3.25"), line.replace("1.26.13", "1.26.10"), line.replace("1.26.13", "2.0.0"), line.replace("1.26.13", "1.026.13"), line.replace("1.26.13", "latest"), line.replace("1.26.13", "1.27.0-rc1"), line.replace("@sha256:" + "b" * 64, ""), line + " # comment", line.replace(" AS gosu-builder", " AS other")):
            with self.subTest(line=bad), self.assertRaises(ValueError):
                parse_builder(bad)

    def test_crlf_and_missing_tail_are_not_normalized(self) -> None:
        for after in (self.after.replace("\n", "\r\n"), self.after.split("\n")[0]):
            self.assertFalse(validate_docker_semantic_change(self.files, self.before, after, self.metadata)["eligible"])


if __name__ == "__main__":
    unittest.main()
