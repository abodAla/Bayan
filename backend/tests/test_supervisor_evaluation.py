"""Evaluation gates must measure the real production planner, not fake results."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from app.agents import supervisor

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
