# Bounded Maven lifecycle transport recovery

## Evidence

On 2026-12-27 native Dependabot PR #127 extended run 52186107099 and owner
repair #131 CI run 52187184724 exhausted three local retries while Maven
Central returned HTTP 429 for `maven-jar-plugin:3.5.1`. Both failed before
semantic test-evidence validation and passed after one failed-job rerun with
no source change. The existing controller recognized the exact SBOM download
cascade but excluded equivalent CI/extended lifecycle transport failures.

## Narrow classification

The new classifier is limited to the four registered Java CI/extended jobs,
their exact Maven wrapper commands, one terminal failed execution step, and
one strictly later skipped semantic-evidence step. The complete timestamp-
bound command group must contain exclusive ERROR-level Central artifact
HTTP429 proof, all three local retry-exhaustion markers exactly once, and
only the two expected runner errors. It reuses the accepted strict Maven
transport parser. Test, compiler, scanner, checksum, unauthorized-host,
missing-evidence-validation, independent and ambiguous failures remain denied.

The normal controller still owns canonical signed Dependabot provenance,
exact current base/head/workflow identity, protected-path refusal, complete
inventories, and the maximum of two workflow attempts. Only failed jobs may
be retried, once; this does not grant merge, status, review, branch or security
exception authority. The generic infrastructure allowlist is unchanged.

The self-check exercises the real recovery controller with mocked transport,
including successful failed-job request, attempt-cap rejection, dry-run,
unsigned/stale/protected subject denial, and negative log/step matrices.

## Lineage

Pre-branch receipt: #131 comment 8133212809. Accepted main
`8c9a7720c461269c8c034d08087ba987eb72a6d3`, tree
`1afc3ba6dc6e53ae718ecd2c13996a05a1ea41bd`. Complete branch inventory: main
only; direct open-PR inventory: empty. #127/#128/#129/#131 are already
accepted and preserved, including the native wrapper upgrade, 43 wrapper
boundary tests and durable standalone-command delivery. No competing or
divergent historical live branch remains. Baseline recovery blob
`142d6774a39373ec71e639a457c8f35e1914ce1f` was hash-verified before its one
import and one classifier-call addition; all other controller bytes remain
unchanged. Local validation: 22 new tests plus 122 existing tests passed.
Native qualification and resulting-main validation remain separate requirements.
