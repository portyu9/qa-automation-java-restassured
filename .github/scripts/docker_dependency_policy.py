"""Narrow, fail-closed policy for signed Dependabot Go builder updates."""
from __future__ import annotations

import re
from typing import Any

DOCKERFILE_PATH = "docker/postgres-test.Dockerfile"
MINIMUM_GO_VERSION = (1, 26, 12)
APPROVED_FLAVOR = "alpine3.24"
BUILDER_LINE = re.compile(
    r"FROM golang:(?P<version>[0-9]+\.[0-9]+\.[0-9]+)-"
    r"(?P<flavor>alpine[0-9]+\.[0-9]+)@sha256:(?P<digest>[0-9a-f]{64}) AS gosu-builder"
)


def parse_builder(line: str) -> dict[str, Any]:
    match = BUILDER_LINE.fullmatch(line)
    if match is None:
        raise ValueError("Go builder must be an official, versioned, digest-pinned golang image")
    result: dict[str, Any] = match.groupdict()
    result["parts"] = tuple(int(part) for part in result["version"].split("."))
    if result["version"] != ".".join(str(part) for part in result["parts"]):
        raise ValueError("Go builder version must be canonical numeric SemVer")
    if result["parts"][0] != 1 or result["parts"] < MINIMUM_GO_VERSION:
        raise ValueError("Go builder is outside the supported security version floor")
    if result["flavor"] != APPROVED_FLAVOR:
        raise ValueError("Go builder must preserve the approved Alpine release")
    return result


def validate_docker_semantic_change(
    files: list[dict[str, Any]],
    base_text: str,
    head_text: str,
    metadata: list[dict[str, str]],
) -> dict[str, Any]:
    """Only a forward Go tag/digest change; every other Dockerfile byte is immutable.

    The caller separately proves an untouched GitHub-signed Dependabot commit,
    current-main parent, exact workflow runs, all gates, and owner approval.
    """
    reasons: list[str] = []
    changes: list[dict[str, str]] = []
    if len(files) != 1 or files[0].get("filename") != DOCKERFILE_PATH:
        reasons.append("Docker updates must change only the governed PostgreSQL Dockerfile")
    elif files[0].get("status") != "modified" or files[0].get("previous_filename"):
        reasons.append("Dockerfile must be modified in place, never added, deleted, or renamed")
    before, separator, before_tail = base_text.partition("\n")
    after, head_separator, after_tail = head_text.partition("\n")
    if not separator or not head_separator or before_tail != after_tail:
        reasons.append("Docker update changed content outside the first Go builder FROM line")
    try:
        old, new = parse_builder(before), parse_builder(after)
    except ValueError as exc:
        reasons.append(str(exc))
        return {"eligible": False, "reasons": reasons, "changes": changes}
    if new["parts"] < old["parts"]:
        reasons.append("Go builder downgrades are never autonomous")
    if new["digest"] == old["digest"]:
        reasons.append("Go builder update must carry a new immutable digest")
    if new["parts"][:2] != old["parts"][:2]:
        update = "semver-minor"
    else:
        # Same-tag upstream rebuilds are patch-class changes, still digest-pinned.
        update = "semver-patch"
    if len(metadata) != 1 or metadata[0].get("name") != "golang":
        reasons.append("Signed Docker metadata must identify exactly golang")
    else:
        item = metadata[0]
        tag = f'{new["version"]}-{new["flavor"]}'
        versions = {tag, f'{tag}@sha256:{new["digest"]}'}
        if item.get("version") not in versions:
            reasons.append("Signed Docker metadata version does not match the new image reference")
        if item.get("updateType") not in {f"version-update:{update}", f"security-update:{update}"}:
            reasons.append("Signed Docker update type does not match the actual version change")
    if not reasons:
        changes.append({"dependency": "golang", "from": before, "to": after, "updateType": update})
    return {"eligible": not reasons, "reasons": reasons, "changes": changes}
