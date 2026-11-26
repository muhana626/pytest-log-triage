from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .models import FailureCluster, FailureRecord, KBEntry, TriageDiagnosis, VALID_CATEGORIES


def load_dotenv(dotenv_path: str | Path = ".env") -> None:
    """Zero-dependency .env loader; never overwrites already-set process environment variables."""
    path = Path(dotenv_path)
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.5-flash-lite",
        "env_key": "GEMINI_API_KEY",
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "env_key": "DEEPSEEK_API_KEY",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5:7b",
        "env_key": "",
    },
}

_RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


@dataclass
class LLMConfig:
    api_key: str
    base_url: str
    model: str
    provider: str = "custom"


def resolve_llm_config(provider: str = "auto") -> LLMConfig:
    """
    Resolve OpenAI-compatible LLM settings from environment variables (or local .env).
    Supports Gemini (GEMINI_API_KEY / GOOGLE_API_KEY), DeepSeek, Ollama, and custom TRIAGE_* env vars.
    """
    load_dotenv()
    prov = (provider or "auto").lower()
    if prov == "auto":
        if os.getenv("TRIAGE_BASE_URL"):
            prov = "custom"
        elif os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
            prov = "gemini"
        elif os.getenv("DEEPSEEK_API_KEY"):
            prov = "deepseek"
        else:
            prov = "gemini"

    preset = PROVIDER_PRESETS.get(prov, {})
    env_key_name = preset.get("env_key", "")
    api_key = os.getenv("TRIAGE_API_KEY") or (os.getenv(env_key_name, "") if env_key_name else "")
    if prov == "gemini" and not api_key:
        api_key = os.getenv("GOOGLE_API_KEY", "")
    if prov == "ollama" and not api_key:
        api_key = "ollama"
    base_url = (os.getenv("TRIAGE_BASE_URL") or preset.get("base_url") or "").rstrip("/")
    model = os.getenv("TRIAGE_MODEL") or preset.get("model") or "gemini-3.5-flash-lite"
    return LLMConfig(api_key=api_key, base_url=base_url, model=model, provider=prov)


def verify_evidence(evidence: str, representative: FailureRecord) -> bool:
    """
    Hard guardrail against LLM hallucination:
    Verify that the cited evidence snippet actually appears in the raw error/traceback/log.
    """
    snippet = " ".join((evidence or "").strip().split())
    if len(snippet) < 4:
        return False
    haystack = " ".join(
        " ".join(
            [
                representative.exc_type,
                representative.exc_message,
                representative.top_frame,
                representative.traceback_excerpt,
                representative.captured_log,
            ]
        ).split()
    )
    if snippet in haystack:
        return True
    # Case-insensitive fallback for minor casing normalization
    return snippet.lower() in haystack.lower()


def extract_json_object(raw_text: str) -> dict:
    """Strip markdown code fences if present and parse a JSON object."""
    cleaned = (raw_text or "").strip()
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("LLM response JSON is not an object")
    return data


def build_llm_prompt(cluster: FailureCluster, similar_mistakes: Sequence[KBEntry]) -> str:
    """
    Construct a tightly constrained prompt with:
      1. Fixed category enum + explicit `unknown` fallback.
      2. Required verbatim `evidence` quote from raw logs.
      3. Dynamic Few-Shot mistake-book examples from `triage_kb.json`.
    """
    lines = [
        "你是资深软件测试开发工程师，请根据以下 pytest 失败日志判断根因。",
        f"可选 category 仅限：{', '.join(VALID_CATEGORIES)}。若日志不足以判断，必须填 unknown。",
        "严格只输出一个 JSON 对象，必须包含字段：category, root_cause, fix_suggestion, evidence, confidence(high|medium|low)。",
        "请使用简洁中文填写 root_cause 和 fix_suggestion；硬性约束：evidence 必须原样摘抄自下方原始报错或日志中的一句关键原文，严禁编造或改写。",
    ]
    if similar_mistakes:
        lines.append("\n【团队历史人工纠错经验（请参考并避免重复误判）】")
        for idx, m in enumerate(similar_mistakes, start=1):
            lines.append(
                f"{idx}. 指纹特征: {m.exc_type} | {m.normalized_message}"
                f" -> 人工确认分类: {m.category}; 真实根因: {m.root_cause}; 排查建议: {m.fix_suggestion}"
            )
            if m.wrong_ai_diagnosis:
                lines.append(f"   (此前错误判断: {m.wrong_ai_diagnosis})")
            if m.mistake_reason:
                lines.append(f"   (错判原因/避坑提示: {m.mistake_reason})")

    rep = cluster.representative
    lines.extend(
        [
            "\n【待分析失败簇】",
            f"指纹 ID: {cluster.fingerprint}（影响 {cluster.count} 条用例）",
            f"异常类型: {rep.exc_type}",
            f"报错信息: {rep.exc_message}",
            f"关键栈帧: {rep.top_frame}",
            f"堆栈节选:\n{rep.traceback_excerpt[:1200]}",
        ]
    )
    if rep.captured_log:
        lines.append(f"捕获日志:\n{rep.captured_log[-1000:]}")
    return "\n".join(lines)


class BaseAnalyzer(ABC):
    @abstractmethod
    def analyze(self, cluster: FailureCluster, similar_mistakes: Sequence[KBEntry]) -> TriageDiagnosis:
        raise NotImplementedError


class RuleOnlyAnalyzer(BaseAnalyzer):
    """Zero-token deterministic rule analyzer usable offline and as an automatic LLM fallback."""

    def analyze(self, cluster: FailureCluster, similar_mistakes: Sequence[KBEntry]) -> TriageDiagnosis:
        rep = cluster.representative
        combined = f"{rep.exc_type} {rep.exc_message} {rep.captured_log}".lower()
        evidence = rep.exc_message.splitlines()[0].strip() if rep.exc_message else rep.exc_type

        if any(k in combined for k in ("timeout", "timed out", "deadline exceeded")):
            category = "env_timeout"
            root_cause = "调用或等待超时，疑似被测服务/设备模拟器响应缓慢或阻塞。"
            fix = "检查服务/模拟器存活状态、端口占用及超时阈值配置。"
            confidence = "medium"
        elif any(
            k in combined
            for k in ("connectionrefused", "connection reset", "broken pipe", "unavailable", "disconnect")
        ):
            category = "connection_error"
            root_cause = "底层通信连接异常或中断，疑似服务未就绪或会话异常关闭。"
            fix = "核查连接初始化、重连机制及 teardown 阶段资源释放情况。"
            confidence = "medium"
        elif rep.exc_type in ("KeyError", "AttributeError", "TypeError", "ValidationError") or any(
            k in combined for k in ("schema", "missing field", "contract")
        ):
            category = "contract_mismatch"
            root_cause = "数据结构或接口契约不匹配（字段缺失或类型漂移）。"
            fix = "比对上下游接口定义/代理封装代码与最近一次变更记录。"
            confidence = "medium"
        elif any(k in combined for k in ("illegal state", "invalid state", "alarm", "busy", "lock")):
            category = "state_conflict"
            root_cause = "状态机迁移异常或前置状态未清理干净导致状态冲突。"
            fix = "检查用例间隔离与 fixture 状态复位逻辑。"
            confidence = "medium"
        elif rep.exc_type == "AssertionError":
            category = "assertion_bug"
            root_cause = "业务结果与预期断言不一致，需确认是代码缺陷还是需求变更。"
            fix = "核对失败用例的输入输出及对应需求/设计文档。"
            confidence = "medium"
        else:
            category = "unknown"
            root_cause = "仅凭基础规则无法明确归因，建议结合完整日志排查或启用 LLM 模式。"
            fix = "查看代表用例完整堆栈与设备运行日志，确认后可用 CLI 录入知识库。"
            confidence = "low"

        return TriageDiagnosis(
            fingerprint=cluster.fingerprint,
            category=category,
            root_cause=root_cause,
            fix_suggestion=fix,
            evidence=evidence,
            confidence=confidence,
            source="rule",
            needs_review=(confidence == "low"),
            review_reason="规则匹配置信度较低" if confidence == "low" else "",
        )


class MockLLMAnalyzer(BaseAnalyzer):
    """Offline mock analyzer for testing LLM orchestration, few-shot wiring, and evidence guardrails."""

    def analyze(self, cluster: FailureCluster, similar_mistakes: Sequence[KBEntry]) -> TriageDiagnosis:
        base = RuleOnlyAnalyzer().analyze(cluster, similar_mistakes)
        hint = f"（已参考 {len(similar_mistakes)} 条历史错题）" if similar_mistakes else ""
        evidence_ok = verify_evidence(base.evidence, cluster.representative)
        needs_review = (not evidence_ok) or base.confidence == "low"
        reason = ""
        if not evidence_ok:
            reason = "证据原文未在原始日志中命中"
        elif base.confidence == "low":
            reason = "模型返回低置信度"
        return TriageDiagnosis(
            fingerprint=cluster.fingerprint,
            category=base.category,
            root_cause=f"[MockLLM]{hint} {base.root_cause}",
            fix_suggestion=base.fix_suggestion,
            evidence=base.evidence,
            confidence=base.confidence,
            source="llm",
            needs_review=needs_review,
            review_reason=reason,
            tokens_used=280,
        )


class OpenAICompatibleAnalyzer(BaseAnalyzer):
    """
    Zero-dependency OpenAI-compatible Chat Completions analyzer.
    Works natively with Google Gemini (`generativelanguage.googleapis.com/v1beta/openai`),
    DeepSeek, Qwen, Ollama, and any OpenAI-compatible relay.
    Features: exponential backoff retry on 429/5xx, strict JSON parsing, and graceful rule fallback.
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "gemini-4-hydrogen",
        timeout_s: float = 45.0,
        max_retries: int = 2,
        backoff_base_s: float = 1.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self._fallback = RuleOnlyAnalyzer()

    def _fallback_diagnosis(
        self, cluster: FailureCluster, similar_mistakes: Sequence[KBEntry], reason: str
    ) -> TriageDiagnosis:
        diag = self._fallback.analyze(cluster, similar_mistakes)
        diag.source = "llm_fallback"
        diag.needs_review = True
        diag.review_reason = reason
        return diag

    def _post_chat_completion(
        self, prompt: str, use_json_mode: bool = True, use_reasoning_effort: bool = True
    ) -> dict:
        endpoint = f"{self.base_url}/chat/completions"
        payload: dict = {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": "You are a concise SDET failure triage assistant. Respond in valid JSON only."},
                {"role": "user", "content": prompt},
            ],
        }
        if use_json_mode:
            payload["response_format"] = {"type": "json_object"}
        if use_reasoning_effort and "generativelanguage.googleapis.com" in self.base_url:
            payload["reasoning_effort"] = "low"

        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _request_with_retry(self, prompt: str) -> dict:
        use_json_mode = True
        use_reasoning_effort = True
        last_err: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                return self._post_chat_completion(
                    prompt,
                    use_json_mode=use_json_mode,
                    use_reasoning_effort=use_reasoning_effort,
                )
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code == 400 and (use_json_mode or use_reasoning_effort):
                    # Some relays/models reject response_format or reasoning_effort; degrade options once.
                    use_json_mode = False
                    use_reasoning_effort = False
                    continue
                if exc.code in _RETRYABLE_HTTP_CODES and attempt < self.max_retries:
                    time.sleep(self.backoff_base_s * (2**attempt))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    time.sleep(self.backoff_base_s * (2**attempt))
                    continue
                raise

        if last_err is not None:
            raise last_err
        raise RuntimeError("Unexpected retry exit")

    def analyze(self, cluster: FailureCluster, similar_mistakes: Sequence[KBEntry]) -> TriageDiagnosis:
        if not self.api_key or not self.base_url:
            return self._fallback_diagnosis(
                cluster,
                similar_mistakes,
                "未检测到 API Key 或 Base URL（可设置 GEMINI_API_KEY 或 TRIAGE_API_KEY），已自动降级为规则归因",
            )

        prompt = build_llm_prompt(cluster, similar_mistakes)
        try:
            raw_resp = self._request_with_retry(prompt)
            content = raw_resp["choices"][0]["message"]["content"]
            tokens = int((raw_resp.get("usage") or {}).get("total_tokens") or 0)
            parsed = extract_json_object(content)
        except Exception as exc:
            return self._fallback_diagnosis(
                cluster,
                similar_mistakes,
                f"LLM 调用或 JSON 解析失败（{type(exc).__name__}），已自动降级为规则归因",
            )

        category = str(parsed.get("category", "unknown")).strip()
        if category not in VALID_CATEGORIES:
            category = "unknown"

        confidence = str(parsed.get("confidence", "low")).strip().lower()
        if confidence not in ("high", "medium", "low"):
            confidence = "low"

        root_cause = str(parsed.get("root_cause", "")).strip()
        fix_suggestion = str(parsed.get("fix_suggestion", "")).strip()
        evidence = str(parsed.get("evidence", "")).strip()

        if not root_cause or not fix_suggestion:
            return self._fallback_diagnosis(
                cluster,
                similar_mistakes,
                "LLM 返回字段不完整，已自动降级为规则归因",
            )

        needs_review = confidence == "low" or category == "unknown"
        review_reason = "模型置信度较低或归类为 unknown" if needs_review else ""

        return TriageDiagnosis(
            fingerprint=cluster.fingerprint,
            category=category,
            root_cause=root_cause,
            fix_suggestion=fix_suggestion,
            evidence=evidence,
            confidence=confidence,  # type: ignore[arg-type]
            source="llm",
            needs_review=needs_review,
            review_reason=review_reason,
            tokens_used=tokens,
        )


def diagnose_clusters(
    clusters: Sequence[FailureCluster],
    kb,
    analyzer: BaseAnalyzer,
    max_workers: int = 4,
) -> tuple[list[TriageDiagnosis], int, int, int]:
    """
    Diagnose each cluster with KB-first + concurrent LLM strategy:
      1. Exact human_verified fingerprint hit -> 0 LLM calls.
      2. Remaining clusters retrieve similar past mistakes and run concurrently.
      3. Hard evidence verification flags unsupported LLM claims as needs_review.
    Returns (diagnoses, kb_hit_count, analyzer_call_count, total_tokens).
    """
    results: dict[int, TriageDiagnosis] = {}
    pending: list[tuple[int, FailureCluster, list[KBEntry]]] = []
    kb_hits = 0

    for idx, cluster in enumerate(clusters):
        hit = kb.lookup_exact(cluster.fingerprint)
        if hit is not None:
            kb_hits += 1
            results[idx] = TriageDiagnosis(
                fingerprint=cluster.fingerprint,
                category=hit.category,
                root_cause=hit.root_cause,
                fix_suggestion=hit.fix_suggestion,
                evidence=cluster.representative.exc_message.splitlines()[0].strip()
                if cluster.representative.exc_message
                else cluster.exc_type,
                confidence="high",
                source="human_verified",
                needs_review=False,
                tokens_used=0,
            )
        else:
            similar = kb.retrieve_similar(cluster, top_k=3)
            pending.append((idx, cluster, similar))

    def _run_one(item: tuple[int, FailureCluster, list[KBEntry]]) -> tuple[int, TriageDiagnosis]:
        idx, cluster, similar = item
        diag = analyzer.analyze(cluster, similar)
        if diag.source == "llm" and not verify_evidence(diag.evidence, cluster.representative):
            diag.needs_review = True
            diag.review_reason = "AI 引用的证据原文在日志中未找到（疑似幻觉）"
        return idx, diag

    if len(pending) <= 1 or max_workers <= 1:
        for item in pending:
            idx, diag = _run_one(item)
            results[idx] = diag
    else:
        workers = max(1, min(max_workers, len(pending)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for idx, diag in pool.map(_run_one, pending):
                results[idx] = diag

    ordered = [results[i] for i in range(len(clusters))]
    total_tokens = sum(d.tokens_used for d in ordered)
    return ordered, kb_hits, len(pending), total_tokens
