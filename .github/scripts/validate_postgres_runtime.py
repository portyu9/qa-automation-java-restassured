"""Validate the repository-owned PostgreSQL Testcontainers runtime provenance."""
from __future__ import annotations

import re
from pathlib import Path

from docker_dependency_policy import parse_builder

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src" / "test" / "java" / "com" / "example" / "db" / "PostgresIntegrationTest.java"
DOCKERFILE = ROOT / "docker" / "postgres-test.Dockerfile"
SECURITY = ROOT / ".github" / "workflows" / "security.yml"

IMAGE_NAME = "qa-restassured-postgres:16.15-hardened"
DOCKERFILE_PATH = "docker/postgres-test.Dockerfile"
POSTGRES_BASE = (
    "postgres:16.15-alpine@sha256:"
    "cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685"
)
GOSU_TAG = "1.19"
GOSU_COMMIT = "6456aaa0f3c854d199d0f037f068eb97515b7513"
# Minimum fixed package revisions within signed Alpine v3.24 repositories.
# Later upstream patches remain valid; older vulnerable revisions do not.
MINIMUM_APK_VERSIONS = {
    "zlib": "1.3.2-r1",
    "musl": "1.2.6-r3",
    "musl-utils": "1.2.6-r3",
    "libcrypto3": "3.5.9-r0",
    "libssl3": "3.5.9-r0",
    "libuuid": "2.42.3-r1",
    "krb5-libs": "1.22.3-r0",
    "libxslt": "1.1.43-r4",
    "busybox": "1.37.0-r32",
    "busybox-binsh": "1.37.0-r32",
    "ssl_client": "1.37.0-r32",
}


def _require(text: str, token: str, surface: str, errors: list[str]) -> None:
    if token not in text:
        errors.append(f"{surface} is missing required PostgreSQL runtime contract: {token}")


def validate(errors: list[str]) -> None:
    for path in (SOURCE, DOCKERFILE, SECURITY):
        if not path.is_file():
            errors.append(f"required PostgreSQL runtime surface is missing: {path.relative_to(ROOT)}")
            return

    source = SOURCE.read_text(encoding="utf-8")
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    security = SECURITY.read_text(encoding="utf-8")

    source_tokens = (
        f'private static final String POSTGRES_IMAGE = "{IMAGE_NAME}";',
        f'Path.of("{DOCKERFILE_PATH}")',
        "new ImageFromDockerfile(POSTGRES_IMAGE, false)",
        ".withDockerfile(POSTGRES_DOCKERFILE)",
        "DockerImageName.parse(POSTGRES_IMAGE_BUILD.get())",
        '.asCompatibleSubstituteFor("postgres")',
        "import org.testcontainers.postgresql.PostgreSQLContainer;",
        "new PostgreSQLContainer(POSTGRES_DOCKER_IMAGE)",
    )
    for token in source_tokens:
        _require(source, token, SOURCE.relative_to(ROOT).as_posix(), errors)

    from_lines = [line.strip() for line in dockerfile.splitlines() if line.strip().startswith("FROM ")]
    if len(from_lines) != 2 or from_lines[-1] != f"FROM {POSTGRES_BASE}":
        errors.append("Dockerfile must retain the governed two-stage build and exact PostgreSQL base")
    else:
        try:
            parse_builder(from_lines[0])
        except ValueError as exc:
            errors.append(f"invalid governed Go builder: {exc}")

    docker_tokens = (
        f"ARG GOSU_COMMIT={GOSU_COMMIT}",
        f"ARG GOSU_TAG={GOSU_TAG}",
        'git -C /src fetch --depth 1 https://github.com/tianon/gosu.git "refs/tags/${GOSU_TAG}"',
        'test "$(git -C /src rev-parse HEAD)" = "$GOSU_COMMIT"',
        "ENV CGO_ENABLED=0",
        "go mod download",
        "go build -trimpath -ldflags='-d -w' -buildvcs=true -o /out/gosu github.com/tianon/gosu",
        'test "$(go env GOVERSION)" = "go${GOLANG_VERSION}"',
        'grep -F "go${GOLANG_VERSION}" /out/gosu-build-info.txt',
        "COPY --from=gosu-builder /out/gosu /usr/local/bin/gosu",
        "apk add --no-cache --upgrade",
        "gosu nobody true",
        "USER postgres",
    )
    for token in docker_tokens:
        _require(dockerfile, token, DOCKERFILE.relative_to(ROOT).as_posix(), errors)

    # Enforce every remediated version floor, no duplicates or omissions.
    # apk verifies repository signatures, and Trivy checks the built image.
    package_floors = re.findall(r"'([a-z][a-z0-9_-]*)>=([^']+)'", dockerfile)
    if len(package_floors) != len(MINIMUM_APK_VERSIONS) or dict(package_floors) != MINIMUM_APK_VERSIONS:
        errors.append("PostgreSQL APK version floors must cover all remediated packages without duplicates or drift")
    if re.search(r"\b(?:wget|curl)\b", dockerfile):
        errors.append("PostgreSQL runtime patches must come from the signed apk repository")

    if re.search(r"\bapk\s+upgrade\b", dockerfile):
        errors.append("PostgreSQL test image must not use a floating apk upgrade operation")
    if re.search(r"^FROM\s+[^\n@]+$", dockerfile, re.MULTILINE):
        errors.append("every PostgreSQL test image FROM reference must be digest-pinned")
    if re.search(r"(?mi)^\s*USER\s+root\s*$", dockerfile):
        errors.append("PostgreSQL test image must not add an explicit root USER declaration")
    user_lines = [line.strip() for line in dockerfile.splitlines() if line.strip().startswith("USER ")]
    if user_lines != ["USER postgres"]:
        errors.append("PostgreSQL test image must declare postgres as its sole explicit final runtime user")
    if "apk info -v" in dockerfile:
        errors.append("PostgreSQL package version checks must use installed-package list output, not apk info metadata")

    security_tokens = (
        "  postgres-image:",
        "python3 .github/scripts/validate_postgres_runtime.py",
        f"POSTGRES_TEST_IMAGE: {IMAGE_NAME}",
        f"POSTGRES_TEST_DOCKERFILE: {DOCKERFILE_PATH}",
        'docker build --pull=false -f "$POSTGRES_TEST_DOCKERFILE" -t "$POSTGRES_TEST_IMAGE" .',
        "scan-type: image",
        "image-ref: ${{ env.POSTGRES_TEST_IMAGE }}",
        "postgres-image-security-evidence-${{ github.run_id }}",
        "needs: [codeql-java, codeql-automation, maven-dependencies, postgres-image, trivy-repository, dependency-review]",
        '[[ "$POSTGRES_IMAGE" == "success" ]]',
    )
    for token in security_tokens:
        _require(security, token, SECURITY.relative_to(ROOT).as_posix(), errors)


def main() -> int:
    errors: list[str] = []
    validate(errors)
    if errors:
        print("PostgreSQL runtime provenance validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(
        "PostgreSQL runtime provenance: Testcontainers build wiring, immutable bases, "
        "gosu source/toolchain, signed Alpine package security floors, non-root runtime, and Security image scan are consistent"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
