# Supply compatible, versioned images explicitly; neither is selected per ticket.
ARG GO_IMAGE=golang:1.27.3-bookworm@sha256:972b4110ba0f47539a975c31e52c64765e1ff19f2d74469ae4a595c6676e80a5
ARG RUNNER_IMAGE=frog-agent-runner:latest
FROM ${GO_IMAGE} AS toolchain
FROM ${RUNNER_IMAGE}

USER root
COPY --from=toolchain /usr/local/go /usr/local/go
ENV PATH="/usr/local/go/bin:${PATH}" \
    GOPATH=/tmp/go \
    GOCACHE=/tmp/go-build \
    GOMODCACHE=/tmp/go-mod \
    GOTMPDIR=/workspace \
    CGO_ENABLED=0 \
    GOTOOLCHAIN=local
# Login shells reset PATH, so expose Go's tools through stable system paths too.
RUN if [ -e /usr/local/bin/go ] || [ -L /usr/local/bin/go ] || \
       [ -e /usr/local/bin/gofmt ] || [ -L /usr/local/bin/gofmt ]; then \
        echo "Refusing to replace existing go or gofmt command" >&2; exit 1; \
    fi \
    && ln -s /usr/local/go/bin/go /usr/local/bin/go \
    && ln -s /usr/local/go/bin/gofmt /usr/local/bin/gofmt \
    && /bin/bash -lc 'test "$(command -v go)" = /usr/local/bin/go && test "$(command -v gofmt)" = /usr/local/bin/gofmt && go version'
USER runner:runner
