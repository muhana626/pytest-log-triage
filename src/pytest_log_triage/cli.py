from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

from .analyzer import resolve_llm_config
from .knowledge import KnowledgeBase, load_last_run_index
from .models import VALID_CATEGORIES

_CATEGORY_HINTS: dict[str, str] = {
    "env_timeout": "环境/调用超时",
    "connection_error": "连接中断/通信失败",
    "contract_mismatch": "接口契约/字段不匹配",
    "state_conflict": "状态机/前置状态冲突",
    "assertion_bug": "业务断言失败/代码缺陷",
    "flaky_test": "偶发抖动/不稳定用例",
    "unknown": "其他/待进一步定位",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pytest-log-triage",
        description="Manage human-verified triage corrections and local knowledge base.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # correct (supports both zero-arg interactive wizard and flag-based automation)
    p_corr = sub.add_parser(
        "correct",
        help="Interactively correct a misdiagnosed cluster (or pass flags for scripting).",
    )
    p_corr.add_argument("fingerprint", nargs="?", default="", help="Optional cluster fingerprint ID (e.g. fp_3c1bf3d3).")
    p_corr.add_argument("--category", choices=VALID_CATEGORIES, default="", help="Verified root-cause category.")
    p_corr.add_argument("--root-cause", default="", help="Human-verified root cause explanation.")
    p_corr.add_argument("--fix", default="", help="Optional troubleshooting or fix suggestion.")
    p_corr.add_argument("--wrong-ai", default="", help="What AI previously misdiagnosed.")
    p_corr.add_argument("--reason", default="", help="Why the previous diagnosis was wrong (stored in mistake-book).")
    p_corr.add_argument("--kb", default="triage_kb.json", help="Path to knowledge base JSON file.")

    # kb list
    p_kb = sub.add_parser("kb", help="Inspect knowledge base entries.")
    kb_sub = p_kb.add_subparsers(dest="kb_action", required=True)
    p_list = kb_sub.add_parser("list", help="List all human-verified entries in triage_kb.json.")
    p_list.add_argument("--kb", default="triage_kb.json", help="Path to knowledge base JSON file.")

    # check (verify LLM API connectivity without printing secrets)
    p_chk = sub.add_parser("check", help="Verify LLM API key detection and live connectivity.")
    p_chk.add_argument("--provider", default="auto", choices=("auto", "gemini", "deepseek", "ollama", "custom"))

    return parser


def _prompt_line(prompt: str, default: str = "", required: bool = False) -> str:
    suffix = f" [回车默认: {default}]" if default else ""
    while True:
        val = input(f"{prompt}{suffix}: ").strip()
        if val:
            return val
        if default:
            return default
        if not required:
            return ""
        print("  不能为空，请重新输入。")


def _run_interactive_correct(args: argparse.Namespace) -> int:
    last_run = load_last_run_index()
    fp = args.fingerprint.strip()

    if not fp:
        if not last_run:
            print("未找到最近一次分诊记录（.triage_cache/last_run.json）。")
            fp = _prompt_line("请直接输入要纠错的指纹 ID（如 fp_3c1bf3d3）", required=True)
        else:
            items = list(last_run.items())
            print("\n=== 最近一次分诊结果 ===")
            for idx, (cid, meta) in enumerate(items, start=1):
                ai_cat = meta.get("ai_category") or "-"
                ai_rc = (meta.get("ai_root_cause") or meta.get("normalized_message") or "")[:44]
                print(f"  [{idx}] {cid} (影响 {meta.get('count', '?')} 条) | {ai_cat} | {ai_rc}")
            print()
            choice = _prompt_line("请输入要纠错的编号（或指纹 ID，输入 q 退出）", required=True)
            if choice.lower() == "q":
                print("已取消。")
                return 0
            if choice.isdigit() and 1 <= int(choice) <= len(items):
                fp = items[int(choice) - 1][0]
            else:
                fp = choice

    meta = last_run.get(fp, {})
    prev_ai_summary = ""
    if meta.get("ai_category") or meta.get("ai_root_cause"):
        prev_ai_summary = f"[{meta.get('ai_category', '')}] {meta.get('ai_root_cause', '')}".strip()

    print(f"\n正在纠错簇: {fp}")
    if meta.get("normalized_message"):
        print(f"错误特征  : {meta.get('exc_type', '')}: {meta.get('normalized_message', '')}")
    if prev_ai_summary:
        print(f"原 AI 判断: {prev_ai_summary}")

    wrong_ai = args.wrong_ai or _prompt_line("1) 错误的根因（原判断）", default=prev_ai_summary)
    root_cause = args.root_cause or _prompt_line("2) 改正后的真实根因", required=True)
    mistake_reason = args.reason or _prompt_line("3) 为什么原判断是错的（写进错题本，便于举一反三，可回车跳过）")

    category = args.category
    if not category:
        print("\n请选择正确的分类编号（回车默认保持原分类或 unknown）：")
        for idx, cat in enumerate(VALID_CATEGORIES, start=1):
            print(f"  [{idx}] {cat:<18} ({_CATEGORY_HINTS.get(cat, '')})")
        default_cat = meta.get("ai_category") if meta.get("ai_category") in VALID_CATEGORIES else "unknown"
        cat_input = _prompt_line("4) 分类编号或名称", default=default_cat)
        if cat_input.isdigit() and 1 <= int(cat_input) <= len(VALID_CATEGORIES):
            category = VALID_CATEGORIES[int(cat_input) - 1]
        elif cat_input in VALID_CATEGORIES:
            category = cat_input
        else:
            category = default_cat

    fix_suggestion = args.fix or _prompt_line("5) 排查/修复建议（可回车跳过）")

    kb = KnowledgeBase(args.kb)
    entry = kb.upsert_correction(
        fingerprint=fp,
        category=category,
        root_cause=root_cause,
        fix_suggestion=fix_suggestion,
        exc_type=meta.get("exc_type", ""),
        normalized_message=meta.get("normalized_message", ""),
        top_frame=meta.get("top_frame", ""),
        wrong_ai_diagnosis=wrong_ai,
        mistake_reason=mistake_reason,
    )
    print(f"\n[OK] 纠错已保存到知识库 ({kb.path})：{entry.fingerprint} -> {entry.category}")
    print("     下次命中同指纹将 0 Token 直接输出该正确结论，相似错误也会参考此次错题理由！")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "correct":
        if not args.fingerprint or not args.root_cause or not args.category:
            return _run_interactive_correct(args)

        kb = KnowledgeBase(args.kb)
        last_run = load_last_run_index()
        meta = last_run.get(args.fingerprint, {})
        prev_ai = f"[{meta.get('ai_category', '')}] {meta.get('ai_root_cause', '')}".strip() if meta.get("ai_root_cause") else ""
        entry = kb.upsert_correction(
            fingerprint=args.fingerprint,
            category=args.category,
            root_cause=args.root_cause,
            fix_suggestion=args.fix,
            exc_type=meta.get("exc_type", ""),
            normalized_message=meta.get("normalized_message", ""),
            top_frame=meta.get("top_frame", ""),
            wrong_ai_diagnosis=args.wrong_ai or prev_ai,
            mistake_reason=args.reason,
        )
        print(f"[OK] 已写入人工纠错知识库 ({kb.path}): {entry.fingerprint} -> {entry.category}")
        if meta:
            print(f"     自动关联特征: {entry.exc_type} | {entry.normalized_message}")
        return 0

    if args.command == "kb" and args.kb_action == "list":
        kb = KnowledgeBase(args.kb)
        if not kb.entries:
            print(f"知识库为空 ({kb.path})")
            return 0
        for e in kb.entries.values():
            print(f"- {e.fingerprint} [{e.category}] ({e.updated_at})")
            if e.normalized_message:
                print(f"  特征: {e.exc_type}: {e.normalized_message}")
            if e.wrong_ai_diagnosis:
                print(f"  原错判: {e.wrong_ai_diagnosis}")
            print(f"  真根因: {e.root_cause}")
            if e.mistake_reason:
                print(f"  错因理由: {e.mistake_reason}")
            print(f"  建议: {e.fix_suggestion}")
        return 0

    if args.command == "check":
        cfg = resolve_llm_config(args.provider)
        print(f"Provider : {cfg.provider}")
        print(f"Base URL : {cfg.base_url}")
        print(f"Model    : {cfg.model}")
        print(f"API Key  : {'已检测到 (len=' + str(len(cfg.api_key)) + ')' if cfg.api_key else '未检测到！'}")
        if not cfg.api_key:
            print("[FAIL] 请先配置系统环境变量 GEMINI_API_KEY（或复制到项目根目录 .env 文件）。")
            return 1
        endpoint = f"{cfg.base_url}/chat/completions"
        payload: dict = {
            "model": cfg.model,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        }
        if "generativelanguage.googleapis.com" in cfg.base_url:
            payload["reasoning_effort"] = "low"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg.api_key}"},
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=45.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            reply = data["choices"][0]["message"]["content"].strip()
            print(f"[OK] 接口连通正常！响应: {reply!r} ({time.perf_counter() - t0:.2f}s)")
            return 0
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="ignore")[:300]
            print(f"[FAIL] HTTP {exc.code}: {err_body}")
            return 1
        except Exception as exc:
            print(f"[FAIL] 连接异常 ({type(exc).__name__}): {exc}")
            return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
