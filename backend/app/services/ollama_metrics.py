"""Ollama /api/generate timings. Nanoseconds, as returned by Ollama.

TTFT is prompt_eval_duration: time until generation starts, not weight load.
TPOT is eval_duration / eval_count. tok/s is eval_count / eval_duration.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_TIMING_KEYS = (
    "load_duration",
    "prompt_eval_count",
    "prompt_eval_duration",
    "eval_count",
    "eval_duration",
    "total_duration",
    "spec_num_accepted_draft_tokens",
    "spec_num_draft_tokens",
    "spec_num_spec_steps",
    "spec_num_spec_tokens",
    "spec_mean_acceptance_length_milli",
    "spec_draft_acceptance_rate_milli",
)

_NS_PER_MS = 1_000_000
_NS_PER_SECOND = 1_000_000_000


def ollama_generation_metrics(raw: Mapping[str, Any] | None) -> dict[str, int]:
    if not raw:
        return {}
    metrics: dict[str, int] = {}
    for key in _TIMING_KEYS:
        value = raw.get(key)
        if type(value) is int:
            metrics[key] = value
        elif type(value) is float and value.is_integer():
            metrics[key] = int(value)
    return metrics


def ollama_token_timing(metrics: Mapping[str, Any] | None) -> dict[str, float | None]:
    payload = metrics or {}
    prompt_ns = payload.get("prompt_eval_duration")
    eval_ns = payload.get("eval_duration")
    eval_count = payload.get("eval_count")
    ttft_ms = prompt_ns / _NS_PER_MS if type(prompt_ns) is int else None
    tpot_ms: float | None = None
    tokens_per_second: float | None = None
    if (
        type(eval_ns) is int
        and type(eval_count) is int
        and eval_count > 0
        and eval_ns > 0
    ):
        tpot_ms = (eval_ns / eval_count) / _NS_PER_MS
        tokens_per_second = eval_count / (eval_ns / _NS_PER_SECOND)
    return {
        "ttft_ms": ttft_ms,
        "tpot_ms": tpot_ms,
        "tokens_per_second": tokens_per_second,
    }
