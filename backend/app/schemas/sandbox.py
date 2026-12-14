"""Strict API schemas for configurable sandbox profiles."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.sandbox.ecosystems import BASE_IMAGE_PATTERNS

EcosystemName = Literal["python", "node", "go"]

_SYSTEM_PACKAGE_PATTERN = r"^[a-zA-Z0-9._+-]+$"
_LANGUAGE_PACKAGE_PATTERN = r"^[a-zA-Z0-9@._/:~^<>=!-]+$"
_UNSAFE_SHELL_TOKENS = (
    "\x00",
    "\n",
    "\r",
    ";",
    "&",
    "|",
    "`",
    "$",
    ">",
    "<",
    "'",
    '"',
    "\\",
)

SystemPackage = Annotated[
    str,
    Field(min_length=1, max_length=64, pattern=_SYSTEM_PACKAGE_PATTERN),
]
LanguagePackage = Annotated[
    str,
    Field(min_length=1, max_length=128, pattern=_LANGUAGE_PACKAGE_PATTERN),
]


class _SandboxModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _validate_base_image(ecosystem: EcosystemName, base_image: str) -> str:
    pattern = BASE_IMAGE_PATTERNS[ecosystem]
    if not re.fullmatch(pattern, base_image):
        raise ValueError(f"base_image for {ecosystem} must match {pattern}")
    return base_image


def _validate_test_command(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("default_test_command must not be empty")
    if any(token in stripped for token in _UNSAFE_SHELL_TOKENS):
        raise ValueError("default_test_command contains unsupported shell metacharacters")
    return stripped


class SandboxProfileCreate(_SandboxModel):
    name: str = Field(min_length=1, max_length=128)
    generation_mode: Literal["auto_repo", "manual"] = "auto_repo"
    ecosystem: EcosystemName
    base_image: str = Field(min_length=1, max_length=128)
    package_manager: Literal["pip", "poetry", "uv", "npm", "pnpm", "yarn", "go"] = "pip"
    system_packages: list[SystemPackage] = Field(default_factory=list, max_length=15)
    language_packages: list[LanguagePackage] = Field(default_factory=list, max_length=25)
    default_test_command: str = Field(min_length=1, max_length=255)
    memory_limit_mb: int = Field(default=512, ge=128, le=2048)
    timeout_seconds: int = Field(default=30, ge=5, le=120)

    @field_validator("default_test_command")
    @classmethod
    def _check_test_command(cls, value: str) -> str:
        return _validate_test_command(value)

    @model_validator(mode="after")
    def _check_base_image(self) -> SandboxProfileCreate:
        _validate_base_image(self.ecosystem, self.base_image)
        return self


class SandboxProfileUpdate(_SandboxModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    generation_mode: Literal["auto_repo", "manual"] | None = None
    ecosystem: EcosystemName | None = None
    base_image: str | None = Field(default=None, min_length=1, max_length=128)
    package_manager: Literal["pip", "poetry", "uv", "npm", "pnpm", "yarn", "go"] | None = None
    system_packages: list[SystemPackage] | None = Field(default=None, max_length=15)
    language_packages: list[LanguagePackage] | None = Field(default=None, max_length=25)
    default_test_command: str | None = Field(default=None, min_length=1, max_length=255)
    memory_limit_mb: int | None = Field(default=None, ge=128, le=2048)
    timeout_seconds: int | None = Field(default=None, ge=5, le=120)

    @field_validator("default_test_command")
    @classmethod
    def _check_test_command(cls, value: str | None) -> str | None:
        return _validate_test_command(value) if value is not None else None


class SandboxProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    generation_mode: str
    ecosystem: str
    base_image: str
    package_manager: str
    system_packages: list[str]
    language_packages: list[str]
    manifest_files: dict[str, str]
    default_test_command: str
    memory_limit_mb: int
    timeout_seconds: int
    manifest_hash: str
    cached_image_tag: str | None
    build_status: Literal["pending", "building", "ready", "failed"]
    build_error: str | None
    last_built_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SandboxPresetResponse(BaseModel):
    key: str
    name: str
    ecosystem: EcosystemName
    base_image: str
    system_packages: list[str]
    language_packages: list[str]
    default_test_command: str
    memory_limit_mb: int = 512
    timeout_seconds: int = 30

    @model_validator(mode="after")
    def _check_preset(self) -> SandboxPresetResponse:
        _validate_base_image(self.ecosystem, self.base_image)
        for package in self.system_packages:
            if not re.fullmatch(_SYSTEM_PACKAGE_PATTERN, package):
                raise ValueError(f"Invalid preset system package: {package}")
        return self
