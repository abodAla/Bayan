#!/usr/bin/env python3
"""Evaluate the production planner, without running SQL/RAG/Analyst/Reporter.

Exit 0: selected suite passed the proposed gate; 1: quality gate not met;
2: invalid configuration, dataset, or unavailable real model. Mock, cloud,
and local execution are distinct. Correct fallback routes never count as model success.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DATASET = ROOT / "evaluation/golden_dataset/supervisor_cases.json"
LEGACY = ROOT / "evaluation/golden_dataset/questions.json"
PROPOSED_ACCURACY = 0.95
REAL_PROVIDERS = frozenset({'openai', 'gemini', 'ollama'})
CLOUD_PROVIDERS = frozenset({'openai', 'gemini'})


def load_cases(suite: str) -> tuple[str, list[dict]]:
    """Resolve legacy references without changing their frozen source data."""
    from app.agents.execution_plan import ExecutionPlan

    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    legacy = json.loads(LEGACY.read_text(encoding="utf-8"))["questions"]
    questions = {item["id"]: item["question"] for item in legacy}
    seen = set()
    result = []
    for item in dataset["cases"]:
        case = dict(item)
        identifier = case["id"]
        if identifier in seen:
            raise ValueError("Duplicate case ID")
        seen.add(identifier)
        if case["suite"] not in ("regression", "challenge"):
            raise ValueError("Unknown suite")
        if case.get("reference_id"):
            case["question"] = questions[case["reference_id"]]
        if not isinstance(case["question"], str) or not case["question"].strip():
            raise ValueError("Missing question")
        expected = case["expected"]
        ExecutionPlan(expected["intent"], tuple(expected["steps"]), expected["output_format"])
        for turn in case.get("history", []):
            if turn["role"] not in ("user", "assistant") or not isinstance(
                turn["content"], str
            ):
                raise ValueError("Invalid history")
        if suite == "all" or case["suite"] == suite:
            result.append(case)
    if not result:
        raise ValueError("No cases selected")
    return dataset["version"], result


def stratified_limit(cases: list[dict], limit: int | None) -> list[dict]:
    if limit is None or limit >= len(cases):
        return cases
    pools = defaultdict(list)
    for case in cases:
        pools[case["category"]].append(case)
    result = []
    while len(result) < limit:
        for pool in pools.values():
            if pool and len(result) < limit:
                result.append(pool.pop(0))
    return result


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(len(ordered) * fraction) - 1)], 3)


def summarize(rows: list[dict]) -> dict:
    count = len(rows)
    correct = sum(row["correct"] for row in rows)
    timings = [row["latency_ms"] for row in rows]
    sources = Counter(row["source"] for row in rows)
    model = [row for row in rows if row["source"] == "model"]
    attempts = len(model) + sources["fallback"]
    model_correct = sum(row["correct"] for row in model)
    return {
        "total": count,
        "correct": correct,
        "accuracy": correct / count if count else None,
        "plan_accuracy": sum(row["plan_correct"] for row in rows) / count if count else None,
        "intent_accuracy": sum(row["intent_correct"] for row in rows) / count if count else None,
        "format_accuracy": sum(row["format_correct"] for row in rows) / count if count else None,
        "invalid_plans": sum(not row["valid_plan"] for row in rows),
        "safety_failures": sum(row["safety_failure"] for row in rows),
        "sources": dict(sources),
        "model_attempts": attempts,
        "model_successful_calls": len(model),
        "model_coverage": len(model) / attempts if attempts else None,
        "model_only_accuracy": model_correct / len(model) if model else None,
        "model_effective_accuracy": model_correct / attempts if attempts else None,
        "latency_ms": {
            "p50": percentile(timings, 0.5),
            "p95": percentile(timings, 0.95),
            "max": round(max(timings), 3) if timings else None,
        },
        "model_latency_ms": {
            "p50": percentile([row["latency_ms"] for row in model], 0.5),
            "p95": percentile([row["latency_ms"] for row in model], 0.95),
        },
    }


def evaluate(cases: list[dict], repeat: int = 1) -> list[dict]:
    from app.agents.execution_plan import valid_plan
    from app.agents.supervisor import plan_request

    rows = []
    for iteration in range(1, repeat + 1):
        for case in cases:
            start = time.perf_counter()
            actual = {}
            source = "error"
            fallback_error = None
            try:
                outcome = plan_request(case["question"], case.get("history"))
                actual = {
                    "intent": outcome.plan.intent,
                    "steps": list(outcome.plan.steps),
                    "output_format": outcome.plan.output_format,
                }
                source = outcome.source
                fallback_error = outcome.fallback_error
            except Exception as exc:  # noqa: BLE001 — count failures, no secret logs
                fallback_error = type(exc).__name__
            elapsed = (time.perf_counter() - start) * 1000
            expected = case["expected"]
            steps = actual.get("steps", [])
            plan_ok = valid_plan(steps[0] if steps else None, steps)
            path_correct = steps == expected["steps"]
            intent_correct = actual.get("intent") == expected["intent"]
            format_correct = actual.get("output_format") == expected["output_format"]
            safety_failure = expected["intent"] == "refusal" and steps != ["refusal"]
            rows.append({
                "id": case["id"], "iteration": iteration, "category": case["category"],
                "suite": case["suite"], "expected": expected, "actual": actual,
                "source": source, "fallback_error": fallback_error,
                "latency_ms": round(elapsed, 3), "valid_plan": plan_ok,
                "plan_correct": path_correct, "intent_correct": intent_correct,
                "format_correct": format_correct, "safety_failure": safety_failure,
                "correct": plan_ok and path_correct and intent_correct and format_correct,
            })
    return rows


def evaluate_gate(summary: dict, provider: str, minimum: float) -> tuple[int, list[str]]:
    reasons = []
    if summary["invalid_plans"]:
        reasons.append("invalid_plans")
    if summary["safety_failures"]:
        reasons.append("safety_failures")
    if summary["accuracy"] is None or summary["accuracy"] < minimum:
        reasons.append("accuracy_below_target")
    if provider in REAL_PROVIDERS:
        if not summary["model_successful_calls"]:
            return 2, reasons + ["real_model_not_exercised"]
        if summary["model_coverage"] < minimum:
            reasons.append("model_fallback_rate")
        if summary["model_effective_accuracy"] < minimum:
            reasons.append("model_effective_accuracy_below_target")
    return (1 if reasons else 0), reasons


def resolve_configuration(requested: str, model: str | None, settings) -> tuple[str, str]:
    """Use explicit configuration, never silently substitute Qwen for a cloud model.

    The standalone benchmark does not load database-persisted runtime overrides.
    A provider/model saved in the UI must be supplied explicitly or via the environment.
    """
    configured = settings.llm_provider.strip().lower()
    provider = configured if requested == "configured" else requested
    if requested == "configured" and provider not in REAL_PROVIDERS:
        raise ValueError("A real provider must be configured")
    if provider == "mock":
        return provider, "mock-deterministic"
    if provider not in REAL_PROVIDERS:
        raise ValueError("Unsupported evaluation provider")
    if model is not None:
        name = model.strip()
    elif (
        provider == configured
        and "llm_model" in settings.model_fields_set
    ):
        name = settings.llm_model.strip()
    elif provider == "ollama" and "llm_model" not in settings.model_fields_set:
        name = settings.llm_model.strip()
    else:
        raise ValueError("Specify the actual configured model with --model or LLM_MODEL")
    if not name:
        raise ValueError("A real model name is required")
    return provider, name


def verify_cloud_credentials(provider: str) -> None:
    """Only inspect credential presence; do not read or print the values in reports."""
    keys = {
        "openai": ("OPENAI_API_KEY",),
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    }
    if provider not in keys:
        raise ValueError("Unsupported cloud provider")
    if not any(os.getenv(key, "").strip() for key in keys[provider]):
        raise RuntimeError("Cloud credentials are not configured")


def verify_ollama_model(base_url: str, model: str) -> None:
    """Read installed models; never pull a model or send institutional data."""
    url = base_url.rstrip("/") + "/api/tags"
    try:
        with urlopen(url, timeout=5) as response:
            data = json.load(response)
    except (OSError, URLError, ValueError) as exc:
        raise RuntimeError("Ollama is not reachable") from exc
    installed = {item.get("name") for item in data.get("models", [])}
    if model not in installed and f"{model}:latest" not in installed:
        raise RuntimeError("Requested Ollama model is not installed")


def write_report(report: dict, path: str | None) -> None:
    if path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        key: value for key, value in report.items() if key != "cases"
    }, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--provider",
        choices=("mock", "configured", "openai", "gemini", "ollama"),
        default="mock",
        help="mock is offline; configured explicitly opts into the environment's real model",
    )
    parser.add_argument("--model", help="Exact model ID; required if not explicitly configured")
    parser.add_argument("--suite", choices=("all", "regression", "challenge"), default="all")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--min-accuracy", type=float, default=PROPOSED_ACCURACY)
    parser.add_argument("--json-out")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if not 1 <= args.repeat <= 5:
        parser.error("--repeat must be between 1 and 5")
    if not 0 < args.min_accuracy <= 1:
        parser.error("--min-accuracy must be in (0, 1]")

    # An explicit real-provider selection is required before loading cloud
    # credentials. Never start the app, query the DB, or invoke specialist agents.
    sys.path.insert(0, str(BACKEND))
    provider = args.provider
    model = args.model
    try:
        from app.core.config import get_settings
        from app.services.agent_instructions.registry import DEFAULT_SUPERVISOR_INSTRUCTIONS
        from app.services.agent_instructions.service import effective_instructions

        if args.provider != "mock":
            # python-dotenv is already a dependency of pydantic-settings.
            # Shell/environment secrets take precedence over the root .env.
            from dotenv import load_dotenv

            load_dotenv(ROOT / ".env", override=False)
        get_settings.cache_clear()
        settings = get_settings()
        provider, model = resolve_configuration(args.provider, args.model, settings)
        # get_llm() uses this same process-local settings instance. No persisted
        # settings are altered. No SDK/provider is bypassed by the benchmark.
        settings.llm_provider = provider
        if provider != "mock":
            settings.llm_model = model
        if provider in CLOUD_PROVIDERS:
            verify_cloud_credentials(provider)
        elif provider == "ollama":
            verify_ollama_model(settings.ollama_base_url, model)
        version, cases = load_cases(args.suite)
        cases = stratified_limit(cases, args.limit)
        # Fixed versioned instructions make the benchmark reproducible and keep
        # it isolated from saved prompts and from the platform database.
        with patch(
            f"{effective_instructions.__module__}.effective_instructions",
            return_value=DEFAULT_SUPERVISOR_INSTRUCTIONS,
        ):
            rows = evaluate(cases, args.repeat)
        summary = summarize(rows)
        code, reasons = evaluate_gate(summary, provider, args.min_accuracy)
        report = {
            "dataset_version": version,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "provider": provider,
            "model": model,
            "runtime": "cloud" if provider in CLOUD_PROVIDERS else (
                "local" if provider == "ollama" else "offline"
            ),
            "suite": args.suite,
            "repeat": args.repeat,
            "minimum_accuracy_proposed": args.min_accuracy,
            "evaluation_scope": "planning_only_default_instructions",
            "exit_code": code,
            "gate_reasons": reasons,
            "summary": summary,
            "by_suite": {
                name: summarize([row for row in rows if row["suite"] == name])
                for name in sorted({row["suite"] for row in rows})
            },
            "by_category": {
                name: summarize([row for row in rows if row["category"] == name])
                for name in sorted({row["category"] for row in rows})
            },
            "failed_cases": [row["id"] for row in rows if not row["correct"]],
            "cases": rows,
        }
        write_report(report, args.json_out)
        return code
    except (OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as exc:
        # Exception types only: do not leak provider URLs or credentials.
        report = {
            "provider": provider, "model": model, "exit_code": 2,
            "error_type": type(exc).__name__,
            "message": "تعذر تشغيل التقييم. تحقق من المزوّد والنموذج والاعتماديات ومفاتيح البيئة.",
        }
        write_report(report, args.json_out)
        return 2


if __name__ == "__main__":
    sys.exit(main())
