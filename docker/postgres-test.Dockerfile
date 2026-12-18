FROM golang:1.26.12-alpine3.24@sha256:331a6c8bb44067c328e5bf9b1dece056b1583432ece8f14fd160166c12fc98ef AS gosu-builder

ARG GOSU_COMMIT=6456aaa0f3c854d199d0f037f068eb97515b7513
ARG GOSU_TAG=1.19

RUN set -eux; \
    apk add --no-cache git; \
    git init /src; \
    git -C /src fetch --depth 1 https://github.com/tianon/gosu.git "refs/tags/${GOSU_TAG}"; \
    git -C /src checkout --detach FETCH_HEAD; \
    test "$(git -C /src rev-parse HEAD)" = "$GOSU_COMMIT"

WORKDIR /src
ENV CGO_ENABLED=0
RUN set -eux; \
    go mod download; \
    go build -trimpath -ldflags='-d -w' -buildvcs=true -o /out/gosu github.com/tianon/gosu; \
    go version -m /out/gosu | tee /out/gosu-build-info.txt; \
    test "$(go env GOVERSION)" = "go${GOLANG_VERSION}"; \
    grep -F "go${GOLANG_VERSION}" /out/gosu-build-info.txt; \
    /out/gosu --version; \
    /out/gosu nobody true

FROM postgres:16.15-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685

COPY --from=gosu-builder /out/gosu /usr/local/bin/gosu

# Preserve immutable image provenance while consuming signed Alpine security updates.
# Remediated package revisions are lower bounds, not fragile exact-index pins.
# The mandatory Trivy image scan still rejects HIGH/CRITICAL CVEs.
RUN set -eux; \
    apk add --no-cache --upgrade \
        'zlib>=1.3.2-r1' \
        'musl>=1.2.6-r3' \
        'musl-utils>=1.2.6-r3' \
        'libcrypto3>=3.5.9-r0' \
        'libssl3>=3.5.9-r0' \
        'libuuid>=2.42.3-r1' \
        'krb5-libs>=1.22.3-r0' \
        'libxslt>=1.1.43-r4' \
        'busybox>=1.37.0-r32' \
        'busybox-binsh>=1.37.0-r32' \
        'ssl_client>=1.37.0-r32'; \
    gosu --version; \
    gosu nobody true

USER postgres
