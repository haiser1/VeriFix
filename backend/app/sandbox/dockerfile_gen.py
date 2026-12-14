"""Deterministic Dockerfile generation for configurable sandbox images."""

from __future__ import annotations

import hashlib
import io
import json
import shlex
import tarfile
from collections.abc import Mapping, Sequence

from app.sandbox.ecosystems import get_ecosystem_spec
from app.sandbox.project_dependencies import ProjectDependencyPlan


def _canonical_packages(packages: Sequence[str]) -> list[str]:
    return sorted(set(packages))


def compute_config_hash(
    ecosystem: str,
    base_image: str,
    system_packages: Sequence[str],
    language_packages: Sequence[str],
) -> str:
    """Hash the rendered build recipe, including template and ecosystem defaults."""
    return compute_image_hash(
        render_dockerfile(ecosystem, base_image, system_packages, language_packages)
    )


def compute_image_hash(dockerfile: str, dependency_fingerprint: str | None = None) -> str:
    """Hash an exact Dockerfile and optional project dependency fingerprint."""
    payload: dict[str, object] = {"dockerfile": dockerfile}
    if dependency_fingerprint is not None:
        payload["dependency_fingerprint"] = dependency_fingerprint
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def image_tag_for(ecosystem: str, config_hash: str) -> str:
    return f"verifix-sbx-{ecosystem}:{config_hash[:12]}"


def _quoted(packages: Sequence[str]) -> str:
    return " ".join(shlex.quote(package) for package in _canonical_packages(packages))


def _dependency_lines(plan: ProjectDependencyPlan) -> list[str]:
    lines = [f"USER {plan.install_user}", f"WORKDIR {plan.workdir}"]
    for name in sorted(plan.files):
        lines.append(
            f"COPY --chown=verifix:verifix {json.dumps([name, f'{plan.workdir}/{name}'])}"
        )
    lines.extend(f"RUN {command}" for command in plan.install_commands)
    return lines


def render_dependency_layer(base_image: str, plan: ProjectDependencyPlan) -> str:
    """Render a project dependency layer on top of an existing toolchain image."""
    lines = [f"FROM {base_image}", "", *_dependency_lines(plan), ""]
    lines.extend(["USER verifix", "WORKDIR /workspace", ""])
    return "\n".join(lines)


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
    *,
    dependency_plan: ProjectDependencyPlan | None = None,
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

    if dependency_plan is not None:
        lines.extend(["", *_dependency_lines(dependency_plan)])

    lines.extend(["", "USER verifix", "WORKDIR /workspace", ""])
    return "\n".join(lines)


def _manifest_copy_lines(manifest_files: Mapping[str, str], target: str) -> list[str]:
    lines: list[str] = []
    for name in sorted(manifest_files):
        lines.append(f"COPY --chown=verifix:verifix {json.dumps([name, f'{target}/{name}'])}")
    return lines


def _python_install_lines(
    manifest_files: Mapping[str, str],
    package_manager: str,
    language_packages: Sequence[str],
) -> list[str]:
    lines = [
        "RUN python -m venv /opt/venv",
        'ENV PATH="/opt/venv/bin:$PATH"',
    ]
    tools = sorted({*language_packages, "pytest"})
    lines.append(f"RUN /opt/venv/bin/pip install --no-cache-dir {shlex.join(tools)}")
    lines.append("WORKDIR /tmp/deps")
    lines.extend(_manifest_copy_lines(manifest_files, "/tmp/deps"))
    requirement_files = sorted(
        name
        for name in manifest_files
        if name.startswith("requirements") and name.endswith(".txt")
    )
    if requirement_files:
        primary = (
            "requirements.txt" if "requirements.txt" in requirement_files else requirement_files[0]
        )
        lines.append(
            f"RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/deps/{primary}"
        )
    elif "pyproject.toml" in manifest_files:
        if package_manager == "uv":
            lines.append(
                "RUN /opt/venv/bin/pip install --no-cache-dir uv "
                "&& UV_PROJECT_ENVIRONMENT=/opt/venv "
                "/opt/venv/bin/uv sync --frozen --no-install-project"
            )
        elif package_manager == "poetry":
            lines.append(
                "RUN /opt/venv/bin/pip install --no-cache-dir poetry "
                "&& POETRY_VIRTUALENVS_CREATE=false /opt/venv/bin/poetry install --no-root"
            )
        else:
            lines.append("RUN /opt/venv/bin/pip install --no-cache-dir /tmp/deps")
    return lines


def _node_install_lines(
    manifest_files: Mapping[str, str],
    package_manager: str,
    language_packages: Sequence[str],
) -> list[str]:
    lines = [
        "RUN mkdir -p /opt/npm /opt/deps && chown -R verifix:verifix /opt/npm /opt/deps",
        "ENV NPM_CONFIG_PREFIX=/opt/npm",
        'ENV PATH="/opt/npm/bin:$PATH"',
        'ENV NODE_PATH="/opt/deps/node_modules"',
        "WORKDIR /opt/deps",
    ]
    lines.extend(_manifest_copy_lines(manifest_files, "/opt/deps"))
    package = manifest_files.get("package.json", "")
    has_vitest = "vitest" in package
    tools = [pkg for pkg in language_packages if pkg != "vitest" or not has_vitest]
    if tools:
        lines.append(f"RUN npm install -g {shlex.join(sorted(tools))}")
    if package_manager == "pnpm":
        lines.append(
            "RUN npm install -g pnpm && pnpm install --frozen-lockfile "
            "--ignore-scripts && chown -R verifix:verifix /opt/deps/node_modules"
        )
    elif package_manager == "yarn":
        lines.append(
            "RUN npm install -g yarn && yarn install --frozen-lockfile --ignore-scripts "
            "&& chown -R verifix:verifix /opt/deps/node_modules"
        )
    elif "package-lock.json" in manifest_files:
        lines.append(
            "RUN npm ci --no-audit --no-fund --ignore-scripts "
            "&& chown -R verifix:verifix /opt/deps/node_modules"
        )
    else:
        lines.append(
            "RUN npm install --no-audit --no-fund --ignore-scripts "
            "&& chown -R verifix:verifix /opt/deps/node_modules"
        )
    lines.append(
        "RUN mkdir -p /workspace && chown verifix:verifix /workspace "
        "&& ln -sfn /opt/deps/node_modules /workspace/node_modules"
    )
    return lines


def _go_install_lines(manifest_files: Mapping[str, str]) -> list[str]:
    lines = [
        "RUN mkdir -p /go && chown -R verifix:verifix /go",
        "ENV GOPATH=/go",
        'ENV PATH="/go/bin:$PATH"',
        "WORKDIR /tmp/deps",
    ]
    lines.extend(_manifest_copy_lines(manifest_files, "/tmp/deps"))
    lines.append("RUN go mod download all")
    return lines


def render_profile_dockerfile(
    ecosystem: str,
    base_image: str,
    package_manager: str,
    system_packages: Sequence[str],
    language_packages: Sequence[str],
    manifest_files: Mapping[str, str],
) -> str:
    """Render the sandbox Dockerfile for one repo-aware sandbox profile."""
    spec = get_ecosystem_spec(ecosystem)
    packages = _canonical_packages([*spec.default_system_packages, *system_packages])
    packages_arg = _quoted(packages)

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
        lines.extend(_python_install_lines(manifest_files, package_manager, language_packages))
    elif ecosystem == "node":
        lines.extend(_node_install_lines(manifest_files, package_manager, language_packages))
    elif ecosystem == "go":
        lines.extend(_go_install_lines(manifest_files))
    else:  # pragma: no cover - guarded by get_ecosystem_spec
        raise ValueError(f"Unsupported ecosystem: {ecosystem}")

    lines.extend(["", "USER verifix", "WORKDIR /workspace", ""])
    return "\n".join(lines)


def build_context_archive(
    dockerfile: str,
    manifest_files: Mapping[str, str],
) -> io.BytesIO:
    """Return an in-memory tar build context with the Dockerfile and manifests."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        _add_context_file(archive, "Dockerfile", dockerfile.encode("utf-8"))
        for name, content in sorted(manifest_files.items()):
            _add_context_file(archive, name, content.encode("utf-8"))
    buffer.seek(0)
    return buffer


def _add_context_file(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    info.mtime = 0
    archive.addfile(info, io.BytesIO(data))
