FROM golang:alpine

ENV HOME=/home/verifix \
    GOCACHE=/home/verifix/.cache/go-build \
    GOPATH=/home/verifix/go

RUN (deluser --remove-home node >/dev/null 2>&1 || true) \
    && (delgroup node >/dev/null 2>&1 || true) \
    && addgroup -g 1000 verifix \
    && adduser -u 1000 -G verifix -h /home/verifix -s /bin/sh -D verifix \
    && mkdir -p /workspace /home/verifix/.cache/go-build /home/verifix/go \
    && chown -R verifix:verifix /workspace /home/verifix

# Warm the build cache so a sandbox run does not recompile the standard
# library inside the 30 second execution timeout.
RUN go build std \
    && chown -R verifix:verifix /home/verifix/.cache/go-build

USER verifix
WORKDIR /workspace
