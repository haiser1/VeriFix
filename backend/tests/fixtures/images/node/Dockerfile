FROM node:22-alpine

ENV HOME=/home/verifix \
    NPM_CONFIG_PREFIX=/opt/npm \
    PATH="/opt/npm/bin:$PATH"

RUN (deluser --remove-home node >/dev/null 2>&1 || true) \
    && (delgroup node >/dev/null 2>&1 || true) \
    && addgroup -g 1000 verifix \
    && adduser -u 1000 -G verifix -h /home/verifix -s /bin/sh -D verifix \
    && mkdir -p /workspace /opt/npm \
    && chown -R verifix:verifix /workspace /opt/npm

USER verifix
WORKDIR /workspace
