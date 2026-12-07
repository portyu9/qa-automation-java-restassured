#!/usr/bin/env bash
set -euo pipefail

# Only a genuine Maven Central 429 can authorize a bounded retry.
# Never reuse a failed attempt's output or claim security evidence from a failed build.
bom="reports/security/maven/security-bom.json"
mkdir -p "$(dirname "$bom")"
log="$(mktemp)"
trap 'rm -f "$log"' EXIT
for attempt in 1 2 3; do
  rm -f "$bom"
  : > "$log"
  if ./mvnw -B -ntp \
    org.cyclonedx:cyclonedx-maven-plugin:makeAggregateBom \
    -DincludeTestScope=true \
    -DoutputFormat=json \
    -DoutputName=security-bom \
    -DoutputDirectory=reports/security/maven \
    -Dcyclonedx.skipAttach=true 2>&1 | tee "$log"; then
    [[ -s "$bom" ]] || { echo "::error::Successful Maven invocation produced no SBOM" >&2; exit 1; }
    exit 0
  fi
  if (( attempt >= 3 )) || ! grep -Eq '(status 429|HTTP[/ ]429|429 Too Many Requests)' "$log"; then
    echo "::error::SBOM Maven invocation failed, and no further 429 retry is authorized" >&2
    exit 1
  fi
  delay=$(( attempt * 15 ))
  echo "::warning::Maven Central rate-limited SBOM attempt ${attempt}/3; retry after ${delay}s" >&2
  sleep "$delay"
done
exit 1
