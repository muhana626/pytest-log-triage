import io
import json
import urllib.error
from unittest.mock import patch

from pytest_log_triage.analyzer import (
    OpenAICompatibleAnalyzer,
    diagnose_clusters,
    extract_json_object,
    resolve_llm_config,
)
from pytest_log_triage.cluster import cluster_failures
from pytest_log_triage.knowledge import KnowledgeBase
from pytest_log_triage.models import FailureRecord
from pytest_log_triage.report import render_html


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _sample_cluster(msg: str = "RPC move_arm to simulator:50100 timed out after 3000ms"):
    rec = FailureRecord(
        nodeid="tests/test_arm.py::test_move",
        phase="call",
        exc_type="TimeoutError",
        exc_message=msg,
        top_frame="rpc_proxy.py:42",
        traceback_excerpt=f"TimeoutError: {msg}",
    )
    return cluster_failures([rec])[0]


def test_resolve_llm_config_detects_gemini_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TRIAGE_API_KEY", raising=False)
    monkeypatch.delenv("TRIAGE_BASE_URL", raising=False)
    monkeypatch.delenv("TRIAGE_MODEL", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    cfg = resolve_llm_config("auto")
    assert cfg.provider == "gemini"
    assert cfg.api_key == "test-gemini-key"
    assert "generativelanguage.googleapis.com/v1beta/openai" in cfg.base_url
    assert cfg.model == "gemini-3.5-flash-lite"


def test_resolve_llm_config_loads_local_dotenv(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for k in ("TRIAGE_API_KEY", "TRIAGE_BASE_URL", "TRIAGE_MODEL", "GEMINI_API_KEY", "GOOGLE_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / ".env").write_text('GEMINI_API_KEY="dotenv-key-123"\n', encoding="utf-8")

    cfg = resolve_llm_config("auto")
    assert cfg.provider == "gemini"
    assert cfg.api_key == "dotenv-key-123"


def test_extract_json_object_strips_markdown_fence():
    raw = '```json\n{"category": "env_timeout", "confidence": "high"}\n```'
    parsed = extract_json_object(raw)
    assert parsed["category"] == "env_timeout"


def test_openai_analyzer_parses_success_and_tracks_tokens(tmp_path):
    cluster = _sample_cluster()
    kb = KnowledgeBase(tmp_path / "kb.json")

    fake_body = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "category": "env_timeout",
                            "root_cause": "模拟器 RPC 响应超时",
                            "fix_suggestion": "检查模拟器负载与端口状态",
                            "evidence": "RPC move_arm to simulator:50100 timed out after 3000ms",
                            "confidence": "high",
                        }
                    )
                }
            }
        ],
        "usage": {"total_tokens": 345},
    }

    analyzer = OpenAICompatibleAnalyzer(
        api_key="k",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-2.5-flash",
    )
    with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_body)):
        diagnoses, kb_hits, calls, total_tokens = diagnose_clusters([cluster], kb, analyzer)

    assert kb_hits == 0
    assert calls == 1
    assert total_tokens == 345
    assert diagnoses[0].source == "llm"
    assert diagnoses[0].needs_review is False


def test_openai_analyzer_retries_on_429_then_succeeds(tmp_path):
    cluster = _sample_cluster()
    kb = KnowledgeBase(tmp_path / "kb.json")
    attempts = {"n": 0}

    fake_body = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "category": "env_timeout",
                            "root_cause": "限流重试后成功归因",
                            "fix_suggestion": "检查端口",
                            "evidence": "timed out after 3000ms",
                            "confidence": "medium",
                        }
                    )
                }
            }
        ],
        "usage": {"total_tokens": 120},
    }

    def fake_urlopen(req, timeout=20.0):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limit"))
        return _FakeHTTPResponse(fake_body)

    analyzer = OpenAICompatibleAnalyzer(
        api_key="k",
        base_url="https://api.example.com/v1",
        max_retries=2,
        backoff_base_s=0.01,
    )
    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        diagnoses, _, _, total_tokens = diagnose_clusters([cluster], kb, analyzer)

    assert attempts["n"] == 2
    assert diagnoses[0].source == "llm"
    assert total_tokens == 120


def test_openai_analyzer_flags_hallucinated_evidence(tmp_path):
    cluster = _sample_cluster()
    kb = KnowledgeBase(tmp_path / "kb.json")
    fake_body = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "category": "env_timeout",
                            "root_cause": "编造的根因",
                            "fix_suggestion": "重装系统",
                            "evidence": "THIS LINE DOES NOT EXIST IN RAW LOGS",
                            "confidence": "high",
                        }
                    )
                }
            }
        ],
        "usage": {"total_tokens": 100},
    }
    analyzer = OpenAICompatibleAnalyzer(api_key="k", base_url="https://api.example.com/v1")
    with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_body)):
        diagnoses, _, _, _ = diagnose_clusters([cluster], kb, analyzer)

    assert diagnoses[0].needs_review is True
    assert "幻觉" in diagnoses[0].review_reason


def test_openai_analyzer_falls_back_gracefully_without_key(tmp_path):
    cluster = _sample_cluster()
    kb = KnowledgeBase(tmp_path / "kb.json")
    analyzer = OpenAICompatibleAnalyzer(api_key="", base_url="")

    diagnoses, _, calls, total_tokens = diagnose_clusters([cluster], kb, analyzer)
    assert calls == 1
    assert total_tokens == 0
    assert diagnoses[0].source == "llm_fallback"
    assert diagnoses[0].category == "env_timeout"
    assert diagnoses[0].needs_review is True


def test_render_html_produces_standalone_report(tmp_path):
    cluster = _sample_cluster()
    kb = KnowledgeBase(tmp_path / "kb.json")
    analyzer = OpenAICompatibleAnalyzer(api_key="", base_url="")
    diagnoses, kb_hits, calls, tokens = diagnose_clusters([cluster], kb, analyzer)

    html_out = render_html(
        total_tests=10,
        failed_tests=1,
        clusters=[cluster],
        diagnoses=diagnoses,
        kb_hits=kb_hits,
        analyzer_calls=calls,
        total_tokens=tokens,
        elapsed_s=0.02,
        mode="llm",
    )
    assert "<!doctype html>" in html_out
    assert cluster.fingerprint in html_out
    assert "env_timeout" in html_out
