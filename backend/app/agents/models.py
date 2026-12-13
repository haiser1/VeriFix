"""Typed structured outputs for every LLM-backed agent."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RootCauseHypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=2000)
    root_cause: str = Field(min_length=1, max_length=4000)
    suspected_files: list[str] = Field(default_factory=list, max_length=10)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    fix_strategy: str = Field(min_length=1, max_length=4000)
    expected_failure_signature: str = Field(default="", max_length=1000)
    confidence: float = Field(ge=0.0, le=1.0)


class ReproPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_path: str = Field(min_length=1, max_length=240)
    test_code: str = Field(min_length=1, max_length=20_000)
    summary: str = Field(min_length=1, max_length=2000)
    expected_failure: str = Field(default="", max_length=1000)


class PatchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diff: str = Field(min_length=1, max_length=500_000)
    test_diff: str | None = Field(default=None, max_length=200_000)
    summary: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)


class RegressionTestPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: dict[str, str] = Field(default_factory=dict)
    test_diff: str = Field(default="", max_length=200_000)
    summary: str = Field(min_length=1, max_length=2000)
