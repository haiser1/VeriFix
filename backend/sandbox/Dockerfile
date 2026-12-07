FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN pip install \
    "pytest>=8.2" \
    "fastapi>=0.115" \
    "pydantic>=2.8" \
    "httpx>=0.27"

WORKDIR /workspace

CMD ["python", "-c", "print('verifix sandbox image ready')"]
