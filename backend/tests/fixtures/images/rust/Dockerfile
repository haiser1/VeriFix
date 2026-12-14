FROM alpine:3.21

ENV CARGO_HOME=/home/verifix/.cargo \
    HOME=/home/verifix \
    RUSTUP_HOME=/usr/local/rustup

RUN apk add --no-cache cargo rust \
    && (deluser --remove-home node >/dev/null 2>&1 || true) \
    && (delgroup node >/dev/null 2>&1 || true) \
    && addgroup -g 1000 verifix \
    && adduser -u 1000 -G verifix -h /home/verifix -s /bin/sh -D verifix \
    && mkdir -p /workspace /home/verifix/.cargo \
    && chown -R verifix:verifix /workspace /home/verifix

USER verifix
WORKDIR /workspace
