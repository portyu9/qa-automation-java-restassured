# Native Dependabot command delivery

## Observed failure and repair

On 2026-12-27 Java PR #127 retained native head
`41efd8eb7c243c537def72cd8db6e4b8dbab6fe3` after genuine-owner refresh
comments 8127880834 and 8130073042 combined a command, a marker and audit
prose. Neither received a Dependabot acknowledgement. Literal-only comment
8132818659 was immediately acknowledged by canonical Dependabot and the bot
produced head `a2ab5c50b23776d7cb50003f3fed14ca88999f88`.
This is observed delivery evidence, not a claim about all undocumented parser behavior.

The existing governance controller still owns canonical provenance, signed intent,
head-bound refresh leases, rebase/recreate escalation and every merge gate. Its
source remains unchanged. A separate accepted-main adapter consumes only its
native-owner refresh intent and delivers a comment containing exactly the bot
command. Audit metadata is never appended to the standalone command.

## Delivery protocol

1. Independently require an unchanged same-repository canonical bot head whose
   only provenance defect is a stale base, signed dependency intent, and the
   configured owner credential identity. Read the complete bounded comment set.
2. Select the newest exact-head native-owner refresh intent. Do not invent a
   new command, retry allowance, or escalation policy.
3. Record a confirmed write-ahead receipt on that intent before posting a command.
   Record the comment-ID floor and the exact intent, head and command identities.
4. Recheck the live PR before the non-idempotent POST. Read back the exact posted
   native-owner comment, then record its ID as delivered.
5. On interruption, adopt a uniquely witnessed matching standalone comment after
   the floor. Never replay an ambiguous POST. Missing, altered, duplicate or
   malformed evidence fails closed rather than producing a false success.

The existing single privileged reconciliation concurrency group serializes these
writes. GitHub comment PATCH is not compare-and-swap: an immediate pre-write
read rejects observed owner edits but cannot atomically exclude a later edit.
An ambiguous reservation without a witnessed command requires investigation; it
is not treated as permission to replay. No branch, review, status, protection,
scanner-threshold or advisory-dismissal authority is added.

## Pre-branch lineage and preservation

Receipts: #127 comments 8132973677 and 8133007250, both before branch creation.
The native upgrade merged during preflight, so the final accepted base is
`74bb126a3f06a68974aa6002f767305eae86a7c1`, tree
`b36327a08c46e37433d75cfcc327bbf5a1a69b58`. Direct open-PR inventory is empty
and the complete branch inventory contains only main. #127, #128 and #129
are already accepted. The native upgrade, wrapper policy and stronger tests
are all preserved. No competing or divergent historical lane branch remains.

Preserved blobs: core controller `01a48d9f147b0a185ae4c43484067bee2671bbb3`,
wrapper policy `8412c6eae85f1d2377ed0a6fc423848e029d07c4`, wrapper tests
`aafe8eb09717d7ffd499ea2ebe4cf2692f355c78`.

## Verification

Run `python .github/scripts/dependabot_refresh_delivery_selfcheck.py` and the
existing governance self-check. The delivery suite covers literal-only payloads,
write-ahead ordering, lost-response recovery, exact owner/head binding, duplicate
and incomplete inventories, concurrent edits, failure propagation, and untrusted
execution rejection. Normal candidate and resulting-main qualification remain
mandatory; comment delivery is not merge authority or a successful CI result.
