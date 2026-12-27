#!/usr/bin/env python3
"""Deliver native Dependabot commands separately from durable governance intent.

The existing owner refresh comments remain the bounded, head-bound intent log.
Dependabot's command comment must contain ONLY its literal command. A write-ahead
receipt prevents an ambiguous POST from being replayed; readback can recover a
successful POST even when its response or final receipt update was lost.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

import dependency_governance as g

STALE = "PR is not rebased directly on the current base branch head"
INTENT = re.compile(r"^<!-- dependency-owner-refresh:v1:([0-9a-f]{40}):([0-9a-f]{40}):(rebase|recreate) -->$", re.MULTILINE)
RECEIPT = re.compile(r"^<!-- dependency-refresh-delivery:v1:(\{[^\n]+\}) -->$", re.MULTILINE)


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise g.GovernanceError("Dependabot command delivery: " + reason)


def positive(value: Any) -> bool:
    return type(value) is int and value > 0


def owner_comment(row: dict[str, Any], config: dict[str, Any]) -> bool:
    user = row.get("user") or {}
    return (user.get("login") == config["ownerApprovalLogin"]
            and user.get("id") == config["ownerApprovalUserId"]
            and "performed_via_github_app" in row
            and row["performed_via_github_app"] is None)


def inventory(owner: g.GitHubApi, number: int) -> list[dict[str, Any]]:
    rows = owner.paginate(f"/issues/{number}/comments")
    require(isinstance(rows, list), "incomplete comment inventory")
    ids = []
    for row in rows:
        require(isinstance(row, dict) and positive(row.get("id"))
                and isinstance(row.get("body"), str), "invalid comment identity")
        ids.append(row["id"])
    require(len(ids) == len(set(ids)), "duplicate comment identities")
    return rows


def receipt_for(body: str, identity: int, head: str, command: str) -> dict[str, Any] | None:
    matches = RECEIPT.findall(body)
    require(body.count("<!-- dependency-refresh-delivery:") == len(matches), "malformed receipt")
    require(len(matches) <= 1, "ambiguous receipts")
    if not matches:
        return None
    try:
        value = json.loads(matches[0])
    except (ValueError, TypeError) as exc:
        raise g.GovernanceError("Dependabot command delivery: invalid receipt JSON") from exc
    require(isinstance(value, dict) and set(value) == {"intent", "head", "command", "floor", "state", "delivered"}, "invalid receipt fields")
    require(value["intent"] == identity and type(value["intent"]) is int
            and value["head"] == head and value["command"] == command
            and positive(value["floor"]) and value["floor"] >= identity, "receipt subject mismatch")
    require(value["state"] in {"sending", "delivered"}, "invalid receipt state")
    require((value["state"] == "sending" and value["delivered"] is None)
            or (value["state"] == "delivered" and positive(value["delivered"])
                and value["delivered"] > value["floor"]), "invalid delivery identity")
    return value


def save(owner: g.GitHubApi, intent: dict[str, Any], state: dict[str, Any]) -> None:
    live = owner.get(f"/issues/comments/{intent['id']}")
    require(isinstance(live, dict) and live.get("id") == intent["id"]
            and live.get("body") == intent["body"], "intent changed before receipt update")
    body = RECEIPT.sub("", intent["body"]).rstrip()
    body += "\n\n<!-- dependency-refresh-delivery:v1:" + json.dumps(state, sort_keys=True, separators=(",", ":")) + " -->"
    result = owner.patch(f"/issues/comments/{intent['id']}", {"body": body})
    require(isinstance(result, dict) and result.get("id") == intent["id"]
            and result.get("body") == body, "receipt PATCH was not confirmed")
    intent["body"] = body


def current(api: g.GitHubApi, number: int, head: str, config: dict[str, Any]) -> None:
    pull = api.get(f"/pulls/{number}")
    require(isinstance(pull, dict) and pull.get("state") == "open"
            and (pull.get("head") or {}).get("sha") == head
            and ((pull.get("head") or {}).get("repo") or {}).get("full_name") == api.repository
            and ((pull.get("base") or {}).get("repo") or {}).get("full_name") == api.repository
            and (pull.get("base") or {}).get("ref") == config["baseBranch"]
            and (pull.get("user") or {}).get("login") == config["botLogin"]
            and (pull.get("user") or {}).get("id") == config["botUserId"], "PR changed before delivery")


def deliver(api: g.GitHubApi, owner: g.GitHubApi, assessment: g.Assessment,
            config: dict[str, Any]) -> dict[str, Any]:
    if assessment.provenance.get("reasons") != [STALE] or not assessment.metadata.get("eligible"):
        return {"decision": "not-a-qualified-refresh-subject"}
    g.verify_owner_identity(owner, config)
    number = assessment.pull.get("number")
    head = (assessment.pull.get("head") or {}).get("sha")
    require(positive(number) and isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head) is not None, "invalid subject")
    current(api, number, head, config)
    rows = inventory(owner, number)
    intents = []
    for row in rows:
        if not owner_comment(row, config):
            continue
        matches = INTENT.findall(row["body"])
        relevant = [item for item in matches if item[0] == head]
        if not relevant:
            continue
        require(len(matches) == len(relevant) == 1, "ambiguous refresh intent")
        command = relevant[0][2]
        require(row["body"].startswith(f"@dependabot {command}\n"), "malformed refresh intent")
        intents.append((row, command))
    if not intents:
        return {"decision": "no-native-owner-intent"}
    # The existing controller alone owns rebase-to-recreate escalation and its
    # per-head budget. Deliver only its newest intent, never invent a new retry.
    intent, command = max(intents, key=lambda item: item[0]["id"])
    literal = "@dependabot " + command
    state = receipt_for(intent["body"], intent["id"], head, command)
    floor = state["floor"] if state else intent["id"]
    sent = [row for row in rows if row["id"] > floor
            and owner_comment(row, config) and row["body"] == literal]
    require(len(sent) <= 1, "ambiguous standalone deliveries; no replay")
    if state and state["state"] == "delivered":
        require(len(sent) == 1 and sent[0]["id"] == state["delivered"], "delivery receipt lost its native comment")
        return {"decision": "already-delivered", "comment": sent[0]["id"]}
    if sent:
        state = {"intent": intent["id"], "head": head, "command": command,
                 "floor": floor, "state": "delivered", "delivered": sent[0]["id"]}
        save(owner, intent, state)
        return {"decision": "recovered-delivery", "comment": sent[0]["id"]}
    require(state is None, "ambiguous prior command POST; refusing automatic replay")
    state = {"intent": intent["id"], "head": head, "command": command,
             "floor": max(row["id"] for row in rows), "state": "sending", "delivered": None}
    save(owner, intent, state)  # Durable intent BEFORE the non-idempotent POST.
    current(api, number, head, config)
    result = owner.post(f"/issues/{number}/comments", {"body": literal})
    require(isinstance(result, dict) and positive(result.get("id")), "command POST returned no identity")
    posted = owner.get(f"/issues/comments/{result['id']}")
    require(isinstance(posted, dict) and posted.get("id") == result["id"]
            and posted["id"] > state["floor"] and owner_comment(posted, config)
            and posted.get("body") == literal, "command readback failed")
    state.update(state="delivered", delivered=posted["id"])
    save(owner, intent, state)
    return {"decision": "delivered", "comment": posted["id"]}


def main() -> None:
    require(os.environ.get("GITHUB_EVENT_NAME") in {"push", "schedule", "workflow_run", "workflow_dispatch"}
            and os.environ.get("GITHUB_REF") == "refs/heads/main", "not trusted-main execution")
    config = g.load_config()
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    api = g.GitHubApi(os.environ.get("GITHUB_TOKEN", ""), repository, config["maxPaginationPages"])
    owner = g.GitHubApi(os.environ.get("DEPENDABOT_OWNER_TOKEN", ""), repository, config["maxPaginationPages"])
    reports = []
    for pull in api.paginate("/pulls?state=open"):
        if ((pull.get("user") or {}).get("login") == config["botLogin"]
                and (pull.get("user") or {}).get("id") == config["botUserId"]):
            assessment = g.assess_pull(api, pull["number"], config, include_qualification=False)
            reports.append({"pr": pull["number"], **deliver(api, owner, assessment, config)})
    print(json.dumps({"refreshDelivery": reports}, sort_keys=True))


if __name__ == "__main__":
    main()
