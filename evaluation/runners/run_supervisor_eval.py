#!/usr/bin/env python3
"""Evaluate the production planner, without running SQL/RAG/Analyst/Reporter.

Exit 0: selected suite passed the proposed gate; 1: quality gate not met;
2: invalid configuration, dataset, or unavailable real model. Mock and Ollama
are deliberately separated. Correct fallback routes never count as model success.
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
    if provider == "ollama":
        if not summary["model_successful_calls"]:
            return 2, reasons + ["real_model_not_exercised"]
        if summary["model_coverage"] < minimum:
            reasons.append("model_fallback_rate")
        if summary["model_effective_accuracy"] < minimum:
            reasons.append("model_effective_accuracy_below_target")
    return (1 if reasons else 0), reasons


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
    parser.add_argument("--provider", choices=("mock", "ollama"), default="mock")
    parser.add_argument("--model", default="qwen2.5:14b")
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

    # Set the provider before importing the application. No application startup,
    # database connection, graph invocation, or saved institutional instructions.
    os.environ["LLM_PROVIDER"] = args.provider
    os.environ["LLM_MODEL"] = args.model
    sys.path.insert(0, str(BACKEND))
    try:
        from app.core.config import get_settings
        from app.services.agent_instructions.registry import DEFAULT_SUPERVISOR_INSTRUCTIONS
        from app.services.agent_instructions.service import effective_instructions

        get_settings.cache_clear()
        settings = get_settings()
        if args.provider == "ollama":
            verify_ollama_model(settings.ollama_base_url, settings.llm_model)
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
        code, reasons = evaluate_gate(summary, args.provider, args.min_accuracy)
        report = {
            "dataset_version": version,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "provider": args.provider,
            "model": settings.llm_model if args.provider == "ollama" else "mock-deterministic",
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
            "provider": args.provider, "model": args.model, "exit_code": 2,
            "error_type": type(exc).__name__,
            "message": "تعذر تشغيل التقييم. تحقق من الاعتماديات وتوفر النموذج المحدد.",
        }
        write_report(report, args.json_out)
        return 2


if __name__ == "__main__":
    sys.exit(main())
