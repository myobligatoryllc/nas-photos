# syntax=docker/dockerfile:1

# Multi-architecture OCI index digests (linux/amd64 + linux/arm64), pinned explicitly.
FROM --platform=$BUILDPLATFORM golang:1.27-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS builder

ARG TARGETARCH
ARG VERSION=1.0.0

WORKDIR /src
COPY go.mod proxy.go ./

RUN CGO_ENABLED=0 GOOS=linux GOARCH="$TARGETARCH" \
    go build -trimpath -ldflags="-s -w -X main.version=${VERSION}" -o /out/companion-proxy ./proxy.go

# Fetch dumbpipe v0.40.2 for TARGETARCH and verify both tarball and extracted binary SHA-256
# against the exact checksums used by the pasted compose file.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) \
        ARCH=x86_64; \
        TAR_SUM=25823c4fb7d10430740a1b57111108c6950c2eb901874a7ebd894bda5894089d; \
        BIN_SUM=71e7a966a8a37fda78ded1f57dc5ca68add9421dddc1948b4101e1f38e0c0d56 ;; \
      arm64) \
        ARCH=aarch64; \
        TAR_SUM=a83c683eabf81cae3238ee7bc77169ff1e7766a4019e1ae1b61b1d4d1c5335f8; \
        BIN_SUM=c663e0e86e9c730264ff60fa4fb9a27036728efc83dd805a193ed83df322233d ;; \
      *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    wget -q -O /tmp/dp.tgz "https://github.com/n0-computer/dumbpipe/releases/download/v0.40.2/dumbpipe-v0.40.2-linux-${ARCH}.tar.gz"; \
    echo "${TAR_SUM}  /tmp/dp.tgz" | sha256sum -c -; \
    tar -xzOf /tmp/dp.tgz ./dumbpipe > /out/dumbpipe; \
    echo "${BIN_SUM}  /out/dumbpipe" | sha256sum -c -; \
    chmod 755 /out/dumbpipe; \
    rm -f /tmp/dp.tgz

FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e

RUN apk add --no-cache libqrencode-tools su-exec ca-certificates \
    && addgroup -g 10001 companion \
    && adduser -D -H -u 10001 -G companion -s /sbin/nologin companion

COPY --from=builder /out/dumbpipe /usr/local/bin/dumbpipe
COPY --from=builder /out/companion-proxy /usr/local/bin/companion-proxy
COPY start.sh /usr/local/bin/start.sh
RUN chmod 755 /usr/local/bin/start.sh

ENTRYPOINT ["/usr/local/bin/start.sh"]
