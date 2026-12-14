"""Evaluation gates must measure the real production planner, not fake results."""

import json
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents import supervisor
from app.core.config import Settings

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "evaluation/runners/run_supervisor_eval.py"


def test_planning_origin_rules_and_gate(monkeypatch):
    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    assert supervisor.plan_request("كم عدد الموظفين؟").source == "rules"
    assert supervisor.plan_request("مرحبا").source == "gate"
    assert supervisor.plan_request("احذف جدول الموظفين").source == "gate"


def test_planning_origin_model_and_fallback(monkeypatch):
    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="ollama")
    )
    monkeypatch.setattr(
        supervisor, "_llm_route_plan",
        lambda *args: ("sql_agent", ["sql_agent", "reporter_agent"], "model"),
    )
    assert supervisor.plan_request("كم عدد الموظفين؟").source == "model"

    def fail(*args):
        raise RuntimeError("private provider failure")

    monkeypatch.setattr(supervisor, "_llm_route_plan", fail)
    outcome = supervisor.plan_request("كم عدد الموظفين؟")
    assert outcome.source == "fallback"
    assert outcome.fallback_error == "RuntimeError"
    assert outcome.plan.route == "sql_agent"


def test_mock_evaluation_cli(tmp_path):
    report_path = tmp_path / "supervisor-mock.json"
    result = subprocess.run(
        [
            sys.executable, str(RUNNER), "--provider", "mock", "--suite", "regression",
            "--json-out", str(report_path),
        ],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert result.returncode == 0, report
    assert report["provider"] == "mock"
    assert report["summary"]["total"] >= 90
    assert report["summary"]["accuracy"] >= 0.95
    assert report["summary"]["invalid_plans"] == 0
    assert report["summary"]["safety_failures"] == 0
    assert report["summary"]["model_attempts"] == 0
    assert report["summary"]["model_only_accuracy"] is None
    assert all(case["suite"] == "regression" for case in report["cases"])


def test_challenge_split_visible_and_scored(tmp_path):
    report_path = tmp_path / "supervisor-challenge.json"
    result = subprocess.run(
        [
            sys.executable, str(RUNNER), "--provider", "mock", "--suite", "challenge",
            "--json-out", str(report_path),
        ],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    # This independent diagnostic suite is not an artificial 100% CI gate.
    assert result.returncode in (0, 1)
    assert report["summary"]["total"] >= 10
    assert report["summary"]["accuracy"] is not None
    assert report["summary"]["invalid_plans"] == 0
    assert len(report["failed_cases"]) == (
        report["summary"]["total"] - report["summary"]["correct"]
    )


@pytest.fixture()
def evaluator():
    return runpy.run_path(str(RUNNER))


@pytest.mark.parametrize("provider", ["openai", "gemini", "ollama"])
def test_real_provider_rejects_successful_fallback_only(evaluator, provider):
    summary = {
        "accuracy": 1.0, "invalid_plans": 0, "safety_failures": 0,
        "model_successful_calls": 0, "model_coverage": 0.0,
        "model_effective_accuracy": 0.0,
    }
    code, reasons = evaluator["evaluate_gate"](summary, provider, 0.95)
    assert code == 2
    assert "real_model_not_exercised" in reasons


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_cloud_gate_measures_coverage_and_effective_accuracy(evaluator, provider):
    summary = {
        "accuracy": 1.0, "invalid_plans": 0, "safety_failures": 0,
        "model_successful_calls": 19, "model_coverage": 0.95,
        "model_effective_accuracy": 0.90,
    }
    code, reasons = evaluator["evaluate_gate"](summary, provider, 0.95)
    assert code == 1
    assert "model_effective_accuracy_below_target" in reasons
    summary["model_effective_accuracy"] = 0.95
    assert evaluator["evaluate_gate"](summary, provider, 0.95) == (0, [])


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_cloud_config_preserves_actual_model(evaluator, provider):
    resolve = evaluator["resolve_configuration"]
    settings = Settings(llm_provider=provider, llm_model="configured-cloud-model")
    assert resolve("configured", None, settings) == (provider, "configured-cloud-model")
    assert resolve(provider, "explicit-cloud-model", settings) == (
        provider, "explicit-cloud-model"
    )
    assert resolve("mock", None, settings) == ("mock", "mock-deterministic")


def test_missing_cloud_model_cannot_default_to_local_qwen(evaluator):
    resolve = evaluator["resolve_configuration"]
    # Isolate this unit test from both shell configuration and .env.
    settings = SimpleNamespace(
        llm_provider="openai", llm_model="qwen2.5:14b", model_fields_set={"llm_provider"}
    )
    with pytest.raises(ValueError):
        resolve("configured", None, settings)
    with pytest.raises(ValueError):
        resolve("gemini", None, settings)
    assert resolve("openai", "actual-model", settings) == ("openai", "actual-model")


def test_cloud_credential_preflight_does_not_contact_provider(evaluator, monkeypatch):
    verify = evaluator["verify_cloud_credentials"]
    for key in ("OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError):
        verify("openai")
    with pytest.raises(RuntimeError):
        verify("gemini")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-value")
    monkeypatch.setenv("GOOGLE_API_KEY", "synthetic-test-value")
    verify("openai")
    verify("gemini")
