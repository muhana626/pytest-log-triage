from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from .analyzer import (
    MockLLMAnalyzer,
    OpenAICompatibleAnalyzer,
    RuleOnlyAnalyzer,
    diagnose_clusters,
    resolve_llm_config,
)
from .cluster import cluster_failures
from .knowledge import KnowledgeBase, save_last_run_index
from .models import FailureRecord
from .report import render_html, render_markdown


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("log-triage", "Failure log clustering and AI triage")
    group.addoption(
        "--triage",
        action="store_true",
        default=False,
        help="Enable failure clustering and triage report generation.",
    )
    group.addoption(
        "--triage-mode",
        action="store",
        default="rule",
        choices=("rule", "mock", "llm"),
        help="Triage analyzer mode: rule (0-token offline), mock, or llm.",
    )
    group.addoption(
        "--triage-provider",
        action="store",
        default="auto",
        choices=("auto", "gemini", "deepseek", "ollama", "custom"),
        help="Preset provider for --triage-mode=llm (default: auto).",
    )
    group.addoption(
        "--triage-workers",
        action="store",
        type=int,
        default=4,
        help="Max concurrent LLM triage workers (default: 4).",
    )
    group.addoption(
        "--triage-out",
        action="store",
        default="triage-report.md",
        help="Output path (.md or .html) for generated triage report.",
    )
    group.addoption(
        "--triage-kb",
        action="store",
        default="triage_kb.json",
        help="Path to local human-verified knowledge base JSON file.",
    )


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("--triage", default=False):
        plugin = LogTriagePlugin(config)
        config.pluginmanager.register(plugin, name="pytest_log_triage_runtime")


def _extract_failure_details(call: pytest.CallInfo[Any], report: pytest.TestReport) -> tuple[str, str, str, str]:
    exc_type = "UnknownError"
    exc_message = ""
    top_frame = "unknown:0"
    traceback_excerpt = str(report.longreprtext or "")

    if call.excinfo is not None:
        exc_type = call.excinfo.typename or type(call.excinfo.value).__name__
        exc_message = str(call.excinfo.value).strip() or exc_type
        try:
            last_entry = call.excinfo.traceback[-1]
            fname = Path(str(last_entry.path)).name
            lineno = getattr(last_entry, "lineno", 0) + 1
            top_frame = f"{fname}:{lineno}"
        except Exception:
            pass
    elif traceback_excerpt:
        last_line = traceback_excerpt.strip().splitlines()[-1]
        exc_message = last_line

    return exc_type, exc_message, top_frame, traceback_excerpt[-1600:]


class LogTriagePlugin:
    def __init__(self, config: pytest.Config) -> None:
        self.config = config
        self.mode: str = config.getoption("--triage-mode")
        self.provider: str = config.getoption("--triage-provider")
        self.workers: int = config.getoption("--triage-workers")
        self.out_path = Path(config.getoption("--triage-out"))
        self.kb_path = Path(config.getoption("--triage-kb"))
        self.total_tests = 0
        self.seen_nodeids: set[str] = set()
        self.failures: list[FailureRecord] = []
        self.summary_lines: list[str] = []

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo[Any]):
        outcome = yield
        report: pytest.TestReport = outcome.get_result()

        if report.when == "call" or (report.when == "setup" and report.failed):
            if item.nodeid not in self.seen_nodeids:
                self.seen_nodeids.add(item.nodeid)
                self.total_tests += 1

        if report.failed:
            exc_type, exc_message, top_frame, tb_excerpt = _extract_failure_details(call, report)
            captured = "\n".join(
                part for part in (report.caplog, report.capstdout, report.capstderr) if part
            )
            self.failures.append(
                FailureRecord(
                    nodeid=item.nodeid,
                    phase=report.when,
                    exc_type=exc_type,
                    exc_message=exc_message,
                    top_frame=top_frame,
                    traceback_excerpt=tb_excerpt,
                    captured_log=captured[-1200:],
                    duration_s=float(getattr(report, "duration", 0.0)),
                )
            )

    def _build_analyzer(self):
        if self.mode == "mock":
            return MockLLMAnalyzer()
        if self.mode == "llm":
            cfg = resolve_llm_config(self.provider)
            return OpenAICompatibleAnalyzer(
                api_key=cfg.api_key,
                base_url=cfg.base_url,
                model=cfg.model,
            )
        return RuleOnlyAnalyzer()

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        t0 = time.perf_counter()
        clusters = cluster_failures(self.failures)
        kb = KnowledgeBase(self.kb_path)
        diagnoses, kb_hits, analyzer_calls, total_tokens = diagnose_clusters(
            clusters, kb, self._build_analyzer(), max_workers=self.workers
        )
        elapsed = time.perf_counter() - t0

        if clusters:
            save_last_run_index(clusters, diagnoses)

        renderer = render_html if self.out_path.suffix.lower() in (".html", ".htm") else render_markdown
        content = renderer(
            total_tests=self.total_tests,
            failed_tests=len(self.failures),
            clusters=clusters,
            diagnoses=diagnoses,
            kb_hits=kb_hits,
            analyzer_calls=analyzer_calls,
            total_tokens=total_tokens,
            elapsed_s=elapsed,
            mode=self.mode,
        )
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self.out_path.write_text(content, encoding="utf-8")

        token_info = f" | Tokens: {total_tokens}" if total_tokens else ""
        self.summary_lines = [
            f"Mode: {self.mode} | Failed: {len(self.failures)} -> Clusters: {len(clusters)} | KB hits: {kb_hits} | Analyzer calls: {analyzer_calls}{token_info}",
            f"Report saved to: {self.out_path.resolve()}",
        ]

    def pytest_terminal_summary(self, terminalreporter, exitstatus, config) -> None:
        if not self.summary_lines:
            return
        terminalreporter.write_sep("-", "pytest-log-triage summary")
        for line in self.summary_lines:
            terminalreporter.write_line(line)
