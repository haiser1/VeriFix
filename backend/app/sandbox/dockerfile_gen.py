"""Deterministic Dockerfile generation for configurable sandbox images."""

from __future__ import annotations

import hashlib
import json
import shlex
from collections.abc import Sequence

from app.sandbox.ecosystems import get_ecosystem_spec


def _canonical_packages(packages: Sequence[str]) -> list[str]:
    return sorted(set(packages))


def compute_config_hash(
    ecosystem: str,
    base_image: str,
    system_packages: Sequence[str],
    language_packages: Sequence[str],
) -> str:
    """Hash the rendered build recipe, including template and ecosystem defaults."""
    payload = {
        "dockerfile": render_dockerfile(ecosystem, base_image, system_packages, language_packages)
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def image_tag_for(ecosystem: str, config_hash: str) -> str:
    return f"verifix-sbx-{ecosystem}:{config_hash[:12]}"


def _quoted(packages: Sequence[str]) -> str:
    return " ".join(shlex.quote(package) for package in _canonical_packages(packages))


def _user_lines(os_family: str) -> list[str]:
    if os_family == "debian":
        return [
            "RUN groupadd --gid 1000 verifix \\",
            "    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash verifix \\",
            "    && mkdir -p /workspace \\",
            "    && chown verifix:verifix /workspace",
        ]
    return [
        "RUN (deluser --remove-home node >/dev/null 2>&1 || true) \\",
        "    && (delgroup node >/dev/null 2>&1 || true) \\",
        "    && addgroup -g 1000 verifix \\",
        "    && adduser -u 1000 -G verifix -h /home/verifix -s /bin/sh -D verifix \\",
        "    && mkdir -p /workspace \\",
        "    && chown verifix:verifix /workspace",
    ]


def render_dockerfile(
    ecosystem: str,
    base_image: str,
    system_packages: Sequence[str],
    language_packages: Sequence[str],
) -> str:
    """Render a deterministic, non-root sandbox image for one ecosystem."""
    spec = get_ecosystem_spec(ecosystem)
    packages = _canonical_packages([*spec.default_system_packages, *system_packages])
    packages_arg = _quoted(packages)
    language_arg = _quoted(language_packages)

    lines = [f"FROM {base_image}", ""]
    if spec.os_family == "debian":
        lines.extend(
            [
                "ENV DEBIAN_FRONTEND=noninteractive",
                "",
                "RUN apt-get update && apt-get install -y --no-install-recommends \\",
                f"        {packages_arg} \\",
                "    && rm -rf /var/lib/apt/lists/*",
                "",
            ]
        )
    else:
        lines.extend(
            [
                f"RUN apk add --no-cache {packages_arg}",
                "",
            ]
        )

    lines.extend([*_user_lines(spec.os_family), ""])

    if ecosystem == "python":
        lines.extend(
            [
                "RUN python -m venv /opt/venv",
                'ENV PATH="/opt/venv/bin:$PATH"',
            ]
        )
        if language_arg:
            lines.append(f"RUN /opt/venv/bin/pip install --no-cache-dir {language_arg}")
    elif ecosystem == "node":
        lines.extend(
            [
                "RUN mkdir -p /opt/npm && chown -R verifix:verifix /opt/npm",
                "ENV NPM_CONFIG_PREFIX=/opt/npm",
                'ENV PATH="/opt/npm/bin:$PATH"',
            ]
        )
        if language_arg:
            lines.extend(
                [
                    "USER verifix",
                    f"RUN npm install -g {language_arg}",
                ]
            )
    elif ecosystem == "go":
        lines.extend(
            [
                "RUN mkdir -p /go && chown -R verifix:verifix /go",
                "ENV GOPATH=/go",
                'ENV PATH="/go/bin:$PATH"',
            ]
        )
        if language_arg:
            lines.extend(
                [
                    "USER verifix",
                    f"RUN go install {language_arg}",
                ]
            )
    else:  # pragma: no cover - guarded by get_ecosystem_spec
        raise ValueError(f"Unsupported ecosystem: {ecosystem}")

    lines.extend(["", "USER verifix", "WORKDIR /workspace", ""])
    return "\n".join(lines)
