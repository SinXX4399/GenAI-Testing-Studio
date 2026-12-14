"""Typed boundaries for evaluation configuration and data sources."""
from dataclasses import dataclass, field
from typing import Any
import pandas as pd


@dataclass(frozen=True)
class EvaluationSettings:
    engine: str
    pure_f1: bool
    evaluator_engine: str
    names: list[str]
    profile: str
    include_reference: bool
    weights: dict[str, float]
    valid: bool
    threshold: int
    critical: bool
    api_type: str
    is_openai: bool
    endpoint: str
    key: str = field(repr=False)
    model: str
    system_prompt: str = field(repr=False)
    timeout: int
    response_mode: str
    ev_policy: dict[str, Any]
    mode: str


@dataclass
class EvaluationSource:
    source: str
    records: list[dict[str, Any]]
    imported_evaluations: dict[int, tuple[int, bool]]
    original_eval_frame: pd.DataFrame | None
    original_eval_sheets: dict[str, pd.DataFrame]
    current: Any = None
    expected: int | None = None
    ref: int | None = None
    resume_eval: bool = False
    q: Any = None
