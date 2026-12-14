FROM alpine:3.21

ENV HOME=/home/verifix \
    JAVA_HOME=/usr/lib/jvm/java-21-openjdk

RUN apk add --no-cache openjdk21-jdk \
    && (deluser --remove-home node >/dev/null 2>&1 || true) \
    && (delgroup node >/dev/null 2>&1 || true) \
    && addgroup -g 1000 verifix \
    && adduser -u 1000 -G verifix -h /home/verifix -s /bin/sh -D verifix \
    && mkdir -p /workspace \
    && chown -R verifix:verifix /workspace

USER verifix
WORKDIR /workspace
