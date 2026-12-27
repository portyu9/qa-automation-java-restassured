# Maven Wrapper implementation governance

The `maven-wrapper` lane covers exactly the existing `mvnw`, `mvnw.cmd`, and
`.mvn/wrapper/maven-wrapper.properties` files, optionally grouped with `pom.xml`.
It is distinct from the existing Maven runtime-distribution update lane.

## Independent proofs

1. The existing accepted-main controller authenticates one untouched, GitHub-signed
   canonical Dependabot commit directly on current main. Owner veto labels,
   age bounds, same-repository identity and configuration controls remain in force.
2. Wrapper intent must name `org.apache.maven.wrapper:maven-wrapper` once, with a
   stable, strictly increasing version and the correct signed update class.
   Runtime URL, SHA-256 and `only-script` distribution type must remain unchanged.
3. Complete immutable base/head Git trees must contain regular files with the
   reviewed modes. Content size and Git blob identity are checked independently
   of the pull-request diff. Renames, deletions, additions and ambiguous inventories
   are rejected.
4. Both old and new launchers must match the exact bytes of their official Maven
   Central `maven-wrapper-distribution-V-only-script.zip` archives, including
   Windows line endings. This preserves customized baselines instead of erasing
   them. The fixed HTTPS registry downloader receives no GitHub credentials,
   rejects redirects, bounds time/size/retries, and never extracts or executes
   downloaded files. ZIP inventory, duplicate, symlink and expansion checks fail
   closed. Observed archive SHA-256 values are evidence, not publisher signatures.
5. Grouped POM updates use the existing XML-scoped semantic validator; extra signed
   dependencies or non-version edits cannot hide behind the wrapper update.
6. Existing exact-head CI, extended, security and docs qualification, owner approval,
   and repeated premerge head/base revalidation remain mandatory and unchanged.
   Unavailable registry evidence is an operational error, not eligibility.

The policy and its self-check are protected manual-review paths. No native bot
branch is edited by governance; existing owner-authenticated rebase/recreate
recovery handles accepted-main advances before fresh qualification.

Run `python .github/scripts/maven_wrapper_policy_selfcheck.py` for negative policy,
transport and real-controller integration regressions. Existing governance and
security self-checks remain separate requirements. A read-only diagnostic checked
both official wrapper 3.3.4 and 3.4.0 archives and the untouched native candidate;
that diagnostic is not a production merge gate and is removed before acceptance.
