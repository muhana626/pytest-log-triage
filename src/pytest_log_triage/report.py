from __future__ import annotations

import html
from typing import Sequence

from .models import FailureCluster, TriageDiagnosis

_SOURCE_LABELS = {
    "human_verified": "人工知识库命中（0 Token）",
    "rule": "本地规则引擎",
    "llm": "AI 归因",
    "llm_fallback": "AI 降级为规则",
}


def render_markdown(
    *,
    total_tests: int,
    failed_tests: int,
    clusters: Sequence[FailureCluster],
    diagnoses: Sequence[TriageDiagnosis],
    kb_hits: int,
    analyzer_calls: int,
    total_tokens: int,
    elapsed_s: float,
    mode: str,
) -> str:
    diag_map = {d.fingerprint: d for d in diagnoses}
    reduction = (1.0 - (len(clusters) / failed_tests)) * 100.0 if failed_tests > 0 else 0.0
    token_part = f" ｜ Token 消耗 `{total_tokens}`" if total_tokens > 0 else ""

    lines = [
        "# Pytest Failure Triage Report",
        "",
        "## 执行总览",
        f"- **运行模式**：`{mode}`",
        f"- **用例统计**：总计 `{total_tests}` ｜ 失败 `{failed_tests}` ｜ 聚类收敛为 **`{len(clusters)}` 个根因簇**（压缩率 `{reduction:.1f}%`）",
        f"- **调用与命中**：知识库直接命中 `{kb_hits}` 簇 ｜ 归因器调用 `{analyzer_calls}` 次{token_part} ｜ 分诊耗时 `{elapsed_s:.2f}s`",
        "",
    ]

    if not clusters:
        lines.append("本次运行无失败用例，无需分诊。")
        return "\n".join(lines) + "\n"

    lines.append("## 根因分诊明细（按影响用例数降序）")
    lines.append("")

    for idx, cluster in enumerate(clusters, start=1):
        d = diag_map[cluster.fingerprint]
        review_badge = f" ⚠️ **[需人工复核：{d.review_reason}]**" if d.needs_review else ""
        src_label = _SOURCE_LABELS.get(d.source, d.source)

        lines.append(
            f"### Cluster #{idx} · `{cluster.fingerprint}` · 影响 `{cluster.count}` 条用例 · 分类：`{d.category}`{review_badge}"
        )
        lines.append(f"- **来源 / 置信度**：{src_label} ｜ `{d.confidence}`")
        lines.append(f"- **归一化错误特征**：`{cluster.exc_type}: {cluster.normalized_message}`")
        lines.append(f"- **关键栈帧**：`{cluster.top_frame}`")
        lines.append(f"- **根因分析**：{d.root_cause}")
        lines.append(f"- **排查建议**：{d.fix_suggestion}")
        lines.append(f"- **日志证据**：`{d.evidence}`")
        lines.append(f"- **代表用例**：`{cluster.representative.nodeid}`")
        if cluster.count > 1:
            preview = "、".join(f"`{nid}`" for nid in cluster.nodeids[:5])
            extra = f" 等共 {cluster.count} 条" if cluster.count > 5 else ""
            lines.append(f"- **受影响用例**：{preview}{extra}")
        lines.append(
            f"- **若判断不准，交互式一键纠错**：`pytest-log-triage correct {cluster.fingerprint}`（或直接运行 `pytest-log-triage correct` 按编号选择）"
        )
        lines.append("")

    return "\n".join(lines)


def render_html(
    *,
    total_tests: int,
    failed_tests: int,
    clusters: Sequence[FailureCluster],
    diagnoses: Sequence[TriageDiagnosis],
    kb_hits: int,
    analyzer_calls: int,
    total_tokens: int,
    elapsed_s: float,
    mode: str,
) -> str:
    """Render a self-contained single-file HTML report (zero external CDN dependencies)."""
    e = html.escape
    diag_map = {d.fingerprint: d for d in diagnoses}
    reduction = (1.0 - (len(clusters) / failed_tests)) * 100.0 if failed_tests > 0 else 0.0

    cards_html: list[str] = []
    if not clusters:
        cards_html.append('<div class="empty-box">本次运行无失败用例，无需分诊。</div>')
    else:
        for idx, cluster in enumerate(clusters, start=1):
            d = diag_map[cluster.fingerprint]
            src_label = _SOURCE_LABELS.get(d.source, d.source)
            src_cls = f"badge-{d.source}"
            review_html = (
                f'<span class="badge badge-warn">需人工复核：{e(d.review_reason)}</span>'
                if d.needs_review
                else ""
            )
            nodeid_items = "".join(f"<li><code>{e(nid)}</code></li>" for nid in cluster.nodeids)
            correct_cmd = f"pytest-log-triage correct {cluster.fingerprint}"

            cards_html.append(
                f"""
                <article class="cluster-card {'card-warn' if d.needs_review else ''}">
                  <div class="card-head">
                    <div class="card-title-group">
                      <span class="cluster-index">#{idx}</span>
                      <code class="fp">{e(cluster.fingerprint)}</code>
                      <span class="badge badge-count">影响 {cluster.count} 条用例</span>
                      <span class="badge badge-cat">{e(d.category)}</span>
                      <span class="badge {src_cls}">{e(src_label)}</span>
                      {review_html}
                    </div>
                    <span class="conf">置信度：{e(d.confidence)}</span>
                  </div>
                  <div class="sig-bar">
                    <span><strong>错误特征：</strong><code>{e(cluster.exc_type)}: {e(cluster.normalized_message)}</code></span>
                    <span class="frame"><strong>栈帧：</strong><code>{e(cluster.top_frame)}</code></span>
                  </div>
                  <dl class="kv">
                    <dt>根因分析</dt><dd>{e(d.root_cause)}</dd>
                    <dt>排查建议</dt><dd>{e(d.fix_suggestion)}</dd>
                    <dt>日志证据</dt><dd><code class="evidence">{e(d.evidence)}</code></dd>
                    <dt>纠错入库</dt><dd><code class="cmd">{e(correct_cmd)}</code></dd>
                  </dl>
                  <details class="cases">
                    <summary>展开查看全部受影响用例（{cluster.count} 条）</summary>
                    <ul>{nodeid_items}</ul>
                  </details>
                </article>
                """
            )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Pytest Failure Triage Report</title>
  <style>
    :root {{
      --ink: #1a2230; --soft: #334155; --muted: #64748b;
      --accent: #1d4e78; --accent-bg: #eef4fa; --line: #e2e8f0;
      --bg: #f8fafc; --card: #ffffff;
      --ok-bg: #ecfdf5; --ok: #047857;
      --warn-bg: #fffbeb; --warn: #b45309; --warn-border: #fcd34d;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 28px 20px 48px; background: var(--bg); color: var(--ink);
      font-family: "Noto Sans SC", "Microsoft YaHei", "PingFang SC", -apple-system, sans-serif;
      font-size: 14px; line-height: 1.6;
    }}
    .wrap {{ max-width: 1020px; margin: 0 auto; }}
    header {{
      display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 12px;
      padding-bottom: 14px; border-bottom: 2px solid var(--accent); margin-bottom: 20px;
    }}
    header h1 {{ margin: 0; font-size: 22px; color: var(--ink); }}
    .meta {{ color: var(--muted); font-size: 13px; }}
    .kpis {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 12px; margin-bottom: 24px;
    }}
    .kpi {{
      background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px;
    }}
    .kpi-label {{ font-size: 12px; color: var(--muted); }}
    .kpi-val {{ font-size: 22px; font-weight: 700; color: var(--accent); margin-top: 4px; }}
    .kpi-sub {{ font-size: 12px; color: var(--soft); margin-top: 2px; }}
    .cluster-card {{
      background: var(--card); border: 1px solid var(--line); border-left: 4px solid var(--accent);
      border-radius: 8px; padding: 16px 18px; margin-bottom: 16px;
      box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
    }}
    .card-warn {{ border-left-color: #d97706; }}
    .card-head {{
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
      margin-bottom: 10px;
    }}
    .card-title-group {{ display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }}
    .cluster-index {{ font-weight: 700; color: var(--accent); font-size: 15px; }}
    code {{
      font-family: "Cascadia Code", Consolas, monospace; font-size: 12.5px;
      background: #f1f5f9; padding: 1px 6px; border-radius: 4px; color: #0f172a;
    }}
    .badge {{
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600;
    }}
    .badge-count {{ background: #fee2e2; color: #b91c1c; }}
    .badge-cat {{ background: var(--accent-bg); color: var(--accent); }}
    .badge-human_verified {{ background: var(--ok-bg); color: var(--ok); }}
    .badge-llm {{ background: #eff6ff; color: #1d4ed8; }}
    .badge-rule, .badge-llm_fallback {{ background: #f1f5f9; color: var(--soft); }}
    .badge-warn {{ background: var(--warn-bg); color: var(--warn); border: 1px solid var(--warn-border); }}
    .conf {{ font-size: 12px; color: var(--muted); }}
    .sig-bar {{
      display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
      background: #f8fafc; border: 1px solid var(--line); border-radius: 6px;
      padding: 8px 12px; margin-bottom: 12px; font-size: 13px;
    }}
    .kv {{ display: grid; grid-template-columns: 78px 1fr; gap: 6px 12px; margin: 0; }}
    .kv dt {{ font-weight: 700; color: var(--soft); }}
    .kv dd {{ margin: 0; color: var(--ink); word-break: break-word; }}
    .evidence {{ background: #fefce8; color: #854d0e; }}
    .cmd {{ font-size: 12px; color: var(--accent); }}
    .cases {{ margin-top: 12px; border-top: 1px dashed var(--line); padding-top: 8px; }}
    .cases summary {{ cursor: pointer; color: var(--accent); font-size: 13px; font-weight: 600; }}
    .cases ul {{ margin: 8px 0 0; padding-left: 18px; }}
    .cases li {{ margin-bottom: 3px; }}
    .empty-box {{
      background: var(--ok-bg); color: var(--ok); border-radius: 8px; padding: 20px; text-align: center; font-weight: 600;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>Pytest Failure Triage Report</h1>
      <div class="meta">模式：<strong>{e(mode)}</strong> ｜ 分诊耗时：{elapsed_s:.2f}s</div>
    </header>
    <section class="kpis">
      <div class="kpi"><div class="kpi-label">用例统计</div><div class="kpi-val">{failed_tests} / {total_tests}</div><div class="kpi-sub">失败 / 总计</div></div>
      <div class="kpi"><div class="kpi-label">聚类收敛</div><div class="kpi-val">{len(clusters)} 簇</div><div class="kpi-sub">去重压缩率 {reduction:.1f}%</div></div>
      <div class="kpi"><div class="kpi-label">知识库直连命中</div><div class="kpi-val">{kb_hits} 簇</div><div class="kpi-sub">人工确认 · 0 Token</div></div>
      <div class="kpi"><div class="kpi-label">归因器调用</div><div class="kpi-val">{analyzer_calls} 次</div><div class="kpi-sub">消耗 {total_tokens} tokens</div></div>
    </section>
    <main>
      {''.join(cards_html)}
    </main>
  </div>
</body>
</html>
"""
