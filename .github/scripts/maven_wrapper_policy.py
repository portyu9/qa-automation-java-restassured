#!/usr/bin/env python3
"""Qualify wrapper implementation bytes, not arbitrary executable-script diffs.

Trust is the conjunction of the caller's signed native Dependabot provenance,
strict version intent, canonical Maven Central HTTPS bytes, immutable Git-tree
identity, unchanged checksum-pinned Maven runtime, and existing terminal gates.
The registry SHA-256 below is an observation, not a publisher signature.
"""
from __future__ import annotations

import hashlib
import io
import re
import stat
import time
import urllib.error
import urllib.request
import zipfile
from typing import Any, Callable

PROPERTIES = ".mvn/wrapper/maven-wrapper.properties"
DEPENDENCY = "org.apache.maven.wrapper:maven-wrapper"
MODES = {PROPERTIES: "100644", "mvnw": "100755", "mvnw.cmd": "100644", "pom.xml": "100644"}
WRAPPER_FILES = frozenset({PROPERTIES, "mvnw", "mvnw.cmd"})
POLICY_FILES = frozenset({".github/scripts/maven_wrapper_policy.py", ".github/scripts/maven_wrapper_policy_selfcheck.py"})
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})")
SHA = re.compile(r"[0-9a-f]{40}")
DISTRIBUTION = re.compile(r"https://repo\.maven\.apache\.org/maven2/org/apache/maven/apache-maven/(?P<v>[0-9]+\.[0-9]+\.[0-9]+)/apache-maven-(?P=v)-bin\.zip")
REGISTRY = "https://repo.maven.apache.org/maven2/org/apache/maven/wrapper/maven-wrapper-distribution"
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_MEMBER = 256 * 1024


class PolicyBlock(ValueError):
    """Candidate semantics or immutable byte identity do not establish eligibility."""


class RegistryError(RuntimeError):
    """Missing upstream evidence must be an operational failure, never a green hold."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise PolicyBlock(message)


def is_wrapper_change(files: list[dict[str, Any]]) -> bool:
    names = [item.get("filename") for item in files]
    return len(names) == len(set(names)) and set(names) in (WRAPPER_FILES, WRAPPER_FILES | {"pom.xml"})


def parse_properties(text: str) -> dict[str, str]:
    require(isinstance(text, str) and len(text.encode("utf-8")) <= 4096, "wrapper properties exceed bounds")
    rows = text.splitlines()
    require(len(rows) == 4 and all("=" in row for row in rows), "wrapper properties must contain four exact entries")
    pairs = [row.split("=", 1) for row in rows]
    result = dict(pairs)
    require(len(result) == 4 and set(result) == {"wrapperVersion", "distributionType", "distributionUrl", "distributionSha256Sum"}, "wrapper properties are duplicate or unreviewed")
    require(VERSION.fullmatch(result["wrapperVersion"]) is not None, "wrapper version must be stable numeric release")
    require(result["distributionType"] == "only-script", "wrapper distribution type must remain only-script")
    require(DISTRIBUTION.fullmatch(result["distributionUrl"]) is not None, "runtime distribution must use canonical Maven Central URL")
    require(re.fullmatch(r"[0-9a-f]{64}", result["distributionSha256Sum"]) is not None, "runtime SHA-256 is not canonical")
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RegistryError("Maven Central redirect refused")


def distribution_url(version: str) -> str:
    require(isinstance(version, str) and VERSION.fullmatch(version) is not None, "invalid upstream wrapper version")
    return f"{REGISTRY}/{version}/maven-wrapper-distribution-{version}-only-script.zip"


def fetch_distribution(version: str) -> bytes:
    # Separate unauthenticated opener: never forward the GitHub/owner credentials.
    url = distribution_url(version)
    opener = urllib.request.build_opener(NoRedirect())
    request = urllib.request.Request(url, headers={"Accept": "application/zip", "User-Agent": "maven-wrapper-provenance"}, method="GET")
    for attempt in range(3):
        try:
            with opener.open(request, timeout=20) as response:
                if response.status != 200 or response.geturl() != url:
                    raise RegistryError("unexpected Maven Central response identity")
                raw = response.read(MAX_ARCHIVE + 1)
            if not raw or len(raw) > MAX_ARCHIVE:
                raise RegistryError("Maven Central archive exceeds size bound or is empty")
            return raw
        except urllib.error.HTTPError as exc:
            if exc.code not in {500, 502, 503, 504} or attempt == 2:
                raise RegistryError(f"Maven Central evidence request failed HTTP {exc.code}") from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if not isinstance(reason, (TimeoutError, ConnectionResetError)) or attempt == 2:
                raise RegistryError("Maven Central evidence transport failed") from exc
        time.sleep(attempt + 1)
    raise RegistryError("Maven Central evidence exhausted bounded reads")


def archive_scripts(raw: bytes) -> dict[str, bytes]:
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_ARCHIVE, "wrapper archive exceeds byte bound")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            require(len(names) == len(set(names)) and set(names) == {"mvnw", "mvnw.cmd", "mvnwDebug", "mvnwDebug.cmd"}, "wrapper archive inventory differs from only-script contract")
            for entry in entries:
                require(not entry.flag_bits & 1 and 0 < entry.file_size <= MAX_MEMBER, "encrypted or oversized wrapper archive member")
                require(stat.S_ISREG(entry.external_attr >> 16), "wrapper archive member is not a regular file")
            return {name: archive.read(name) for name in ("mvnw", "mvnw.cmd")}
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise PolicyBlock("invalid wrapper distribution archive") from exc


def read_bound_files(api: Any, commit: str) -> tuple[dict[str, str], dict[str, str]]:
    require(isinstance(commit, str) and SHA.fullmatch(commit) is not None, "invalid immutable source commit")
    record = api.get(f"/git/commits/{commit}")
    require(isinstance(record, dict) and record.get("sha") == commit, "source commit identity mismatch")
    tree_id = (record.get("tree") or {}).get("sha")
    require(isinstance(tree_id, str) and SHA.fullmatch(tree_id) is not None, "source tree identity missing")
    tree = api.get(f"/git/trees/{tree_id}?recursive=1")
    require(isinstance(tree, dict) and tree.get("sha") == tree_id and tree.get("truncated") is False, "source tree is truncated or has wrong identity")
    rows = tree.get("tree")
    require(isinstance(rows, list) and len(rows) < 4096 and all(isinstance(row, dict) for row in rows), "source tree inventory is malformed or unbounded")
    paths = [row.get("path") for row in rows]
    require(all(isinstance(path, str) for path in paths) and len(paths) == len(set(paths)), "source tree has duplicate or malformed paths")
    contents, blobs = {}, {}
    for path, mode in MODES.items():
        matches = [row for row in rows if row.get("path") == path]
        require(len(matches) == 1, f"missing exact source path: {path}")
        entry = matches[0]
        require(entry.get("type") == "blob" and entry.get("mode") == mode, f"unreviewed source mode: {path}")
        require(type(entry.get("size")) is int and 0 < entry["size"] <= MAX_MEMBER, f"unbounded source file: {path}")
        text = api.file_at(path, commit)
        require(isinstance(text, str), "source content must be UTF-8 text")
        data = text.encode("utf-8")
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        require(len(data) == entry["size"] and blob == entry.get("sha"), f"source content does not match immutable tree: {path}")
        contents[path], blobs[path] = text, blob
    return contents, blobs


def validate_wrapper_update(api: Any, files: list[dict[str, Any]], base: str, head: str,
                            metadata: list[dict[str, str]], config: dict[str, Any],
                            validate_pom: Callable[..., dict[str, Any]],
                            fetch_archive: Callable[[str], bytes] | None = None) -> dict[str, Any]:
    try:
        require(is_wrapper_change(files), "wrapper update must change both launchers and properties, optionally pom.xml only")
        require(all(item.get("status") == "modified" and not item.get("previous_filename") for item in files), "wrapper files must be modified, not added, renamed or removed")
        require(isinstance(metadata, list) and all(isinstance(item, dict) and isinstance(item.get("name"), str) for item in metadata), "signed wrapper metadata is malformed")
        names = [item["name"] for item in metadata]
        require(len(names) == len(set(names)) and names.count(DEPENDENCY) == 1, "wrapper intent must have one unambiguous signed dependency")
        before, _ = read_bound_files(api, base)
        after, after_blobs = read_bound_files(api, head)
        require(all(item.get("sha") == after_blobs[item["filename"]] for item in files), "changed-file response does not match exact head tree")
        old, new = parse_properties(before[PROPERTIES]), parse_properties(after[PROPERTIES])
        require({k: v for k, v in old.items() if k != "wrapperVersion"} == {k: v for k, v in new.items() if k != "wrapperVersion"}, "wrapper implementation update must preserve runtime URL, checksum and type")
        previous = tuple(map(int, old["wrapperVersion"].split(".")))
        following = tuple(map(int, new["wrapperVersion"].split(".")))
        require(following > previous, "wrapper implementation must strictly increase")
        risk = "major" if previous[0] != following[0] else "minor" if previous[1] != following[1] else "patch"
        signed = next(item for item in metadata if item["name"] == DEPENDENCY)
        update = signed.get("updateType")
        require(update in {f"version-update:semver-{risk}", f"security-update:semver-{risk}"} and update in config["ecosystems"]["maven"]["allowedUpdateTypes"], "signed wrapper update class contradicts monotonic transition")
        require(not signed.get("version") or signed["version"] == new["wrapperVersion"], "signed wrapper version contradicts candidate")
        remaining = [item for item in metadata if item["name"] != DEPENDENCY]
        changes = [{"ecosystem": "maven-wrapper", "name": DEPENDENCY, "from": old["wrapperVersion"], "to": new["wrapperVersion"], "risk": risk}]
        if remaining or before["pom.xml"] != after["pom.xml"]:
            pom = validate_pom(before["pom.xml"], after["pom.xml"], remaining, config)
            require(pom.get("eligible") is True, "grouped POM update failed existing semantic policy: " + "; ".join(pom.get("reasons", [])))
            changes.extend(pom["changes"])
        receipts = []
        for properties, contents in ((old, before), (new, after)):
            version = properties["wrapperVersion"]
            raw = (fetch_archive or fetch_distribution)(version)
            official = archive_scripts(raw)
            require(all(contents[path].encode("utf-8") == official[path] for path in official), "wrapper launcher bytes differ from official Maven Central only-script distribution")
            receipts.append({"version": version, "url": distribution_url(version), "sha256": hashlib.sha256(raw).hexdigest()})
        return {"eligible": True, "reasons": [], "changes": changes, "wrapperProvenance": receipts}
    except PolicyBlock as exc:
        return {"eligible": False, "reasons": [str(exc)], "changes": []}
