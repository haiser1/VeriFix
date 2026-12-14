FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    HOME=/home/verifix \
    PATH="/opt/venv/bin:$PATH" \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_NO_CACHE_DIR=1 \
    PIP_RETRIES=10 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 1000 verifix \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash verifix \
    && mkdir -p /workspace \
    && chown verifix:verifix /workspace

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir \
        "fastapi>=0.115" \
        "httpx>=0.27" \
        "pydantic>=2.8" \
        "pytest>=8.2" \
        "sentry-sdk>=3.0" \
        "uvicorn[standard]>=0.30"

USER verifix
WORKDIR /workspace
