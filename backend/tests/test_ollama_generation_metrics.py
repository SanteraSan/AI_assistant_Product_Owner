from scripts.run_rag_evaluation import build_eval_jsonl_record
from app.services.ollama_metrics import ollama_generation_metrics, ollama_token_timing


def test_metrics_keep_ollama_nanosecond_fields_only() -> None:
    metrics = ollama_generation_metrics(
        {
            "response": "answer",
            "load_duration": 5_000_000_000,
            "prompt_eval_duration": 1_500_000_000.0,
            "eval_duration": True,
            "eval_count": 10,
            "done": True,
        }
    )

    assert metrics == {
        "load_duration": 5_000_000_000,
        "prompt_eval_duration": 1_500_000_000,
        "eval_count": 10,
    }


def test_ttft_is_prompt_eval_not_load_and_rates_use_seconds() -> None:
    rates = ollama_token_timing(
        {
            "load_duration": 9_000_000_000,
            "prompt_eval_duration": 2_000_000_000,
            "eval_duration": 4_000_000_000,
            "eval_count": 8,
        }
    )

    assert rates["ttft_ms"] == 2000.0
    assert rates["tpot_ms"] == 500.0
    assert rates["tokens_per_second"] == 2.0


def test_jsonl_record_stores_timings_without_changing_quality_flags() -> None:
    flags = {"non_empty_response": True, "response_has_required_markers": False}
    record = build_eval_jsonl_record(
        run_id="run-1",
        scenario_id="pdf_text_ingestion",
        model="qwen3.8:latest",
        provider="ollama",
        latency_ms=12000,
        source_count=0,
        quality_flags=flags,
        error=None,
        ollama_metrics={
            "prompt_eval_duration": 3_000_000_000,
            "eval_duration": 6_000_000_000,
            "eval_count": 12,
            "load_duration": 0,
        },
    )

    assert flags == {
        "non_empty_response": True,
        "response_has_required_markers": False,
    }
    assert record["quality_flags"] == flags
    assert record["failed_flags"] == ["response_has_required_markers"]
    assert record["passed"] is False
    assert record["zero_sources"] is True
    assert record["ttft_ms"] == 3000.0
    assert record["tpot_ms"] == 500.0
    assert record["tokens_per_second"] == 2.0
    assert record["ttft_definition"] == "prompt_eval_duration"
    assert record["ollama_metrics_ns"]["load_duration"] == 0
