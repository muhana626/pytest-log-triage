# pytest-log-triage

一个轻量的 `pytest` 失败日志分诊插件。它在测试会话结束后自动收集失败用例，先通过本地正则脱敏与指纹聚类将重复报错合并，再结合本地知识库与可选的 LLM 接口输出根因归因报告（Markdown 或单文件 HTML）。

仅依赖 Python >= 3.10 与 `pytest >= 7.0`，不引入第三方大模型 SDK，支持离线纯规则运行，也可对接 Gemini、DeepSeek、Ollama 及任意 OpenAI 兼容接口。

## 核心工作流

1. **失败采集**：通过 `pytest` hook 收集失败用例的异常类型、报错信息、最内层栈帧及捕获日志。
2. **本地聚类（0 Token）**：剥离时间戳、UUID、IP/端口、十六进制地址及耗时等动态字段，先按 `(exc_type, normalized_message, top_frame)` 精确聚合，再对同异常类型做 token Jaccard 相似度合并。
3. **知识库优先**：查询本地 `triage_kb.json`，命中已人工确认的指纹时直接输出确认结论，不调用模型。
4. **LLM 归因与护栏**：未命中的簇按簇并发调用模型（每个簇仅发 1 条代表样本），并自动检索知识库中相似的历史纠错记录作为 Few-Shot 参考；对模型返回的 `evidence` 原文做日志命中校验，调用失败或解析异常时自动降级为规则归因。
5. **报告输出**：根据输出文件后缀生成 `.md` 或单文件 `.html` 报告，并将当次聚类索引缓存在 `.triage_cache/last_run.json` 供后续纠错使用。

---

## 安装

在项目根目录以可编辑模式安装：

```bash
pip install -e .
```

安装完成后会自动注册：
- `pytest` 插件入口（`pytest11`）
- 命令行工具 `pytest-log-triage`（也可通过 `python -m pytest_log_triage.cli` 调用）

---

## 快速使用

### 1. 纯规则离线模式（默认，无需 API Key）

```bash
# 生成 Markdown 报告（默认输出到 triage-report.md）
pytest examples/demo_suite --triage

# 生成单文件 HTML 报告
pytest examples/demo_suite --triage --triage-mode=rule --triage-out=triage-report.html
```

### 2. 启用 LLM 归因模式

支持通过系统环境变量或当前目录的 `.env` 文件配置密钥（参考 [.env.example](.env.example)）。

**使用 Google Gemini API：**

```powershell
# PowerShell
$env:GEMINI_API_KEY="your_api_key"
pytest examples/demo_suite --triage --triage-mode=llm --triage-out=triage-report.html
```

**使用 DeepSeek 或其他 OpenAI 兼容接口：**

```powershell
$env:TRIAGE_API_KEY="your_api_key"
$env:TRIAGE_BASE_URL="https://api.deepseek.com/v1"
$env:TRIAGE_MODEL="deepseek-chat"
pytest examples/demo_suite --triage --triage-mode=llm --triage-out=triage-report.html
```

**使用本地 Ollama（无需 API Key）：**

```bash
pytest examples/demo_suite --triage --triage-mode=llm --triage-provider=ollama --triage-out=triage-report.html
```

运行前可先检测配置与接口连通性：

```bash
pytest-log-triage check
```

---

## 参数与配置参考

### 1. pytest 命令行参数

启用插件需传入 `--triage`，完整参数如下：

| 参数 | 可选值 / 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--triage` | 开关（flag） | `False` | 启用失败聚类与分诊报告生成 |
| `--triage-mode` | `rule` / `mock` / `llm` | `rule` | 归因模式：`rule` 离线规则、`mock` 本地模拟 LLM、`llm` 真实模型 |
| `--triage-provider` | `auto` / `gemini` / `deepseek` / `ollama` / `custom` | `auto` | `--triage-mode=llm` 时使用的服务预设；`auto` 按环境变量自动选择 |
| `--triage-workers` | `int` | `4` | LLM 并发归因的最大线程数 |
| `--triage-out` | 文件路径 | `triage-report.md` | 报告输出路径；后缀为 `.html`/`.htm` 时生成 HTML，其余生成 Markdown |
| `--triage-kb` | 文件路径 | `triage_kb.json` | 本地人工知识库文件路径 |

### 2. 环境变量说明

插件在解析配置时会自动加载当前工作目录下的 `.env` 文件（不会覆盖进程中已存在的环境变量）。

| 环境变量 | 适用范围 | 说明 |
| :--- | :--- | :--- |
| `TRIAGE_API_KEY` | 通用 | 最高优先级的 API Key，会覆盖各厂商默认 Key 变量 |
| `TRIAGE_BASE_URL` | 通用 | 自定义 OpenAI 兼容接口地址（如 `https://api.deepseek.com/v1`），设置后 `auto` 模式切为 `custom` |
| `TRIAGE_MODEL` | 通用 | 覆盖默认模型名称（如 `gemini-4-hydrogen`、`deepseek-chat`、`qwen2.5:7b`） |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | `gemini` | 自动选择 `gemini` 预设（端点 `https://generativelanguage.googleapis.com/v1beta/openai`，默认模型 `gemini-3.5-flash-lite`） |
| `DEEPSEEK_API_KEY` | `deepseek` | 自动选择 `deepseek` 预设（端点 `https://api.deepseek.com/v1`，默认模型 `deepseek-chat`） |

各预设默认值：

| Provider | Base URL | 默认模型 |
| :--- | :--- | :--- |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-3.5-flash-lite` |
| `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` |
| `ollama` | `http://localhost:11434/v1` | `qwen2.5:7b` |

### 3. 根因分类枚举

所有规则引擎、LLM 归因与人工纠错均使用统一分类：

| 分类名 | 含义 |
| :--- | :--- |
| `env_timeout` | 环境响应慢、接口或设备调用超时 |
| `connection_error` | 连接拒绝、重置或底层通信中断 |
| `contract_mismatch` | 字段缺失、接口契约变更或类型不匹配 |
| `state_conflict` | 状态机迁移异常或前置状态未复位 |
| `assertion_bug` | 业务结果与断言预期不符 |
| `flaky_test` | 偶发抖动或不稳定用例 |
| `unknown` | 信息不足，需人工补充日志排查 |

---

## CLI 子命令（人工纠错与知识库）

当某条聚类结果归因不准确时，可将人工确认的结论写入 `triage_kb.json`。后续运行中，相同指纹将直接命中知识库（0 Token）；未精确命中但特征相似的新错误，会自动把历史纠错记录注入 LLM Prompt 作为参考。

### 1. `pytest-log-triage correct` — 录入人工纠错

**交互式模式（推荐）：**

```bash
# 自动列出最近一次运行的错误簇和原判断，按编号选择并填写即可
pytest-log-triage correct

# 或直接指定指纹进入该簇的交互提示
pytest-log-triage correct fp_3c1bf3d3
```

交互过程会自动回填原判断，只需输入：改正后的真实根因、原判断错因（可选）、选择分类编号、排查建议（可选）。

**非交互式参数模式（适用于脚本集成）：**

```bash
pytest-log-triage correct fp_3c1bf3d3 \
  --category contract_mismatch \
  --root-cause "上游接口字段改名未同步代理层" \
  --reason "KeyError 属于字段契约漂移，非状态未初始化" \
  --fix "核对接口定义并同步更新代理封装" \
  --kb triage_kb.json
```

| 参数 | 必填（非交互模式） | 默认值 | 说明 |
| :--- | :---: | :--- | :--- |
| `fingerprint` | 是 | - | 报告中的簇指纹 ID（如 `fp_3c1bf3d3`） |
| `--category` | 是 | - | 正确分类，须为上述 7 个枚举值之一 |
| `--root-cause` | 是 | - | 人工确认的真实根因 |
| `--fix` | 否 | 默认提示 | 排查或修复建议 |
| `--wrong-ai` | 否 | 自动读取上次结果 | 此前 AI 的错误判断内容 |
| `--reason` | 否 | 空 | 说明原判断为何错误，用于相似错误的 Few-Shot 提示 |
| `--kb` | 否 | `triage_kb.json` | 目标知识库路径 |

### 2. `pytest-log-triage kb list` — 查看知识库

```bash
pytest-log-triage kb list [--kb triage_kb.json]
```

### 3. `pytest-log-triage check` — 检查 LLM 连通性

```bash
pytest-log-triage check [--provider auto|gemini|deepseek|ollama|custom]
```

---

## CI 集成示例

### GitLab CI

```yaml
regression_triage:
  stage: test
  script:
    - pip install -e .
    - pytest tests/ --triage --triage-mode=llm --triage-out=triage-report.html
  artifacts:
    when: always
    paths:
      - triage-report.html
```

### GitHub Actions

仓库已内置完整示例，见 [.github/workflows/ci.yml](.github/workflows/ci.yml)。

---

## 评测与开发

### 运行单元测试

```bash
pytest -v
```

### 运行 100 条模拟失败评测集

评测脚本位于 `eval/run_eval.py`，基于 `eval/golden_cases.json` 展开 100 条涵盖 6 类根因的模拟失败用例，统计聚类压缩率、归因准确率、证据命中率、Token 消耗与耗时：

```bash
# 离线规则评测
python eval/run_eval.py --mode rule

# 真实模型评测（需配置 API Key）
python eval/run_eval.py --mode llm
```

参考实测结果（`gemini-3.5-flash-lite`，`--triage-workers=4`）：

| 模式 | 原始失败数 | 归因调用次数 | 调用降幅 | Token 消耗 | 耗时 | 分类准确率 | 证据命中率 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `rule`（离线） | 100 | 6（本地） | 94.0% | 0 | 0.004s | 100.0% (6/6) | 100.0% (6/6) |
| `llm`（真实 API） | 100 | 6 | 94.0% | 2,228 | 8.36s | 83.3% (5/6) | 100.0% (6/6) |

---

## 目录结构

```text
pytest-log-triage/
├── pyproject.toml                  # 包配置、pytest11 插件入口与 CLI 注册
├── .env.example                    # 环境变量配置模板
├── src/pytest_log_triage/
│   ├── models.py                   # 数据模型与分类枚举
│   ├── cluster.py                  # 日志归一化脱敏与两级聚类
│   ├── knowledge.py                # triage_kb.json 读写、精确命中与相似检索
│   ├── analyzer.py                 # 规则 / Mock / OpenAI 兼容并发归因器与证据校验
│   ├── report.py                   # Markdown 与单文件 HTML 报告渲染
│   ├── plugin.py                   # pytest Hook 接入
│   └── cli.py                      # correct / kb list / check 命令实现
├── tests/                          # 单元测试与 pytester 端到端测试
├── eval/                           # 100 条模拟失败评测集与评估脚本
├── examples/demo_suite/            # 24 条模拟半导体/RPC 失败演示套件
└── .github/workflows/ci.yml        # GitHub Actions CI 配置
```
