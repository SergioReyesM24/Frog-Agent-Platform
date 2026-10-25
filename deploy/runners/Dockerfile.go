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
RUN go version
USER runner:runner
