# CodeAuditAgent — LLM-based Static Analysis Audit Tool

## 1. 项目概述

**CodeAuditAgent** (LLM-based Static Analysis) 利用大语言模型对静态分析工具（SAST）输出的缺陷报告进行自动审计，判断每个缺陷是真报（True Positive）还是误报（False Positive）。

核心流程：
1. 解析源代码，提取函数/结构体摘要（Tree-sitter 或 Doxygen）
2. 转换 SAST 报告为 SARIF 标准格式
3. 根据缺陷追踪路径切出相关代码片段
4. 组装 Prompt 调用 LLM 进行逐缺陷审计
5. 输出结构化审计报告（JSON + CSV）

---

## 2. 快速开始

### 2.1 一键运行

```bash
bash run.sh \
  --source /path/to/source_code \
  --report /path/to/sast_report.xml \
  --intermediate-dir ./output \
  --output ./output/result.json \
  --limit 10
```

### 2.2 分步运行

```bash
# Step 1: 源码摘要 → function_summary.json
python3 -m SourceSummarizer /path/to/source_code -o ./output/function_summary.json

# Step 2: SAST报告 → SARIF
python3 -m FormatConverter /path/to/sast_report.xml --source-dir /path/to/source_code -o ./output/report.sarif

# Step 3: LLM审计 → 最终报告
python3 Analysis.py \
  --source /path/to/source_code \
  --summary ./output/function_summary.json \
  --sarif ./output/report.sarif \
  --output ./output/result.json \
  --limit 10

# 或者
python3 -m AuditService \
  --source /path/to/source_code \
  --summary ./output/function_summary.json \
  --sarif ./output/report.sarif \
  --output ./output/result.json \
  --limit 10

```

### 2.3 仅生成 Prompt（不调用 LLM）

```bash
python3 Analysis.py \
  --mode prompt \
  --source /path/to/source_code \
  --sarif ./output/report.sarif \
  --summary ./output/function_summary.json \
  --output ./prompts.txt
```

---

## 3. 架构总览

```
┌─────────────────────────────────────────────────────────────────┐
│                       CodeAuditAgent 系统架构                              │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  ┌──────────────────┐   ┌──────────────────┐                    │
│  │ SourceSummarizer │   │ FormatConverter  │  独立工具（零LLM依赖）│
│  │ (源码→函数摘要)   │   │ (SAST报告→SARIF)  │                    │
│  └────────┬─────────┘   └────────┬─────────┘                    │
│           │                      │                              │
│           ▼                      ▼                              │
│  ┌──────────────────┐   ┌──────────────────┐                    │
│  │function_summary  │   │   report.sarif   │  中间产物（可复用）  │
│  │     .json        │   │                  │                    │
│  └────────┬─────────┘   └────────┬─────────┘                    │
│           │                      │                              │
│           └──────────┬───────────┘                              │
│                      ▼                                          │
│  ┌──────────────────────────────────────┐                       │
│  │           Analysis.py                │  5阶段流水线           │
│  │  CodeSlicer → LLMAudit → ReportGen  │                       │
│  └────────────────┬─────────────────────┘                       │
│                   │                                             │
│                   ▼                                             │
│  ┌──────────────────────────────────────┐                       │
│  │            LLM API                   │                       │
│  │     (DeepSeek / Qwen / ...)          │                       │
│  └────────────────┬─────────────────────┘                       │
│                   │                                             │
│                   ▼                                             │
│  ┌──────────────────────────────────────┐                       │
│  │   analysis_result.json + .csv        │  最终报告              │
│  └──────────────────────────────────────┘                       │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

---

## 4. 模块说明

### 4.1 `run.sh` — 一键编排脚本

3 步全流程自动化，支持 `--intermediate-dir` 指定中间产物目录。

| 参数 | 缩写 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--source` | `-c` | 是 | | 源代码目录 |
| `--report` | `-x` | 是 | | SAST 缺陷报告文件 |
| `--intermediate-dir` | | 否 | 临时目录 | 中间产物存放目录 |
| `--output` | `-o` | 否 | `analysis_result.json` | 最终输出路径 |
| `--parser` | | 否 | `tree-sitter` | 解析后端：`tree-sitter` / `doxygen` |
| `--language` | `-l` | 否 | 自动检测 | 语言：`c`, `cpp`, `go`, `python`, `java` |
| `--mode` | `-m` | 否 | `assistant` | 分析模式：`assistant` / `prompt` |
| `--model` | | 否 | `llm.yaml` | LLM 配置 YAML 文件路径（如 `flxa.yaml`） |
| `--prompt-dir` | | 否 | `prompts` | Prompt 模板目录 |
| `--limit` | | 否 | 无限制 | 限制分析的缺陷数量 |
| `--bugid` | | 否 | | 只分析指定 MD5 ID 的缺陷 |
| `--force-parse` | | 否 | | 强制重新解析（忽略缓存） |

中间产物目录结构：
```
<intermediate-dir>/
├── function_summary.json   # Step 1 产出
└── report.sarif            # Step 2 产出
```

---

### 4.2 `SourceSummarizer` — 源码摘要工具

将源代码解析为结构化函数/类/结构体摘要 JSON。支持 Tree-sitter（默认）和 Doxygen 两种后端。

```bash
python3 -m SourceSummarizer <source_dir> [options]
```

| 参数 | 说明 |
|------|------|
| `source_dir` | 源代码目录路径 |
| `--output`, `-o` | 输出 JSON 路径（默认：`function_summary.json`） |
| `--backend` | 解析后端：`tree-sitter`（默认）/ `doxygen` |
| `--language`, `-l` | 语言：`c`/`cpp`/`go`/`python`/`java`（默认自动检测） |
| `--doxyparse` | Doxygen 后端所需：doxyparse 可执行文件路径 |
| `--doxyparse-nopre` | Doxygen 后端可选：无预处理版本路径 |
| `--force`, `-f` | 强制重新解析，忽略已有缓存 |

支持的 Tree-sitter 语言及文件扩展名：

| 语言 | 扩展名 |
|------|--------|
| C | `.c`, `.h` |
| C++ | `.cpp`, `.cxx`, `.cc`, `.hpp`, `.hxx`, `.hh` |
| Go | `.go` |
| Python | `.py`, `.pyi` |
| Java | `.java` |

---

### 4.3 `FormatConverter` — SAST 报告格式转换器

将各种 SAST 工具的报告转换为 SARIF v2.1.0 标准格式。支持格式自动检测 + 转换脚本匹配。

```bash
python3 -m FormatConverter <report_path> --source-dir <dir> [options]
```

| 参数 | 说明 |
|------|------|
| `report_path` | SAST 报告文件路径 |
| `--source-dir`, `-s` | **必填**：被扫描项目的源码根目录 |
| `--output`, `-o` | 输出 SARIF JSON 路径（默认：stdout） |

**已支持的 SAST 格式：**

| 格式 ID | 来源工具 | 检测特征 |
|---------|---------|---------|
| `codesense` | CodeSense / UbiSec / Saga | XML 根元素 `<UbiSec>`, `<BugCollection>` |
| `coverity` | Coverity | JSON `{"type": "Coverity issues"}` |
| `klocwork` | Klocwork | JSON 含 `"code"` + `"taxonomies"` 字段 |
| `semgrep` | Semgrep | JSON 含 `"results"` + `"errors"` 字段 |

转换脚本位于 `FormatConverter/converters/<format_id>_to_sarif.py`，新增格式只需添加对应的转换脚本即可。

---

### 4.4 `Analysis.py` — 主分析入口

读入 `function_summary.json` + SARIF，执行代码切片 → LLM 审计 → 报告生成的 5 阶段流水线。

```bash
python3 Analysis.py --source <dir> (--report <xml> | --sarif <json>) [options]
```

| 参数 | 缩写 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--source` | `-c` | 是 | | 源代码目录 |
| `--report` | `-x` | 条件 | | SAST 报告文件（与 `--sarif` 二选一） |
| `--sarif` | | 条件 | | 预生成的 SARIF JSON（跳过 FormatConverter） |
| `--summary` | | 否 | | 预生成的 function_summary.json（跳过 SourceSummarizer） |
| `--output` | `-o` | 否 | `analysis_result.json` | 输出文件路径 |
| `--mode` | `-m` | 否 | `assistant` | `assistant`（调 LLM）/ `prompt`（仅生成 Prompt） |
| `--parser` | | 否 | `tree-sitter` | 解析后端：`tree-sitter` / `doxygen` |
| `--language` | `-l` | 否 | 自动检测 | 语言覆盖 |
| `--parser-output` | `-s` | 否 | `function_summary.json` | 函数摘要 JSON 路径 |
| `--model` | | 否 | `DeepSeek` | LLM 模型配置名 |
| `--prompt-dir` | | 否 | `prompts` | Prompt 模板目录 |
| `--limit` | | 否 | | 限制分析的缺陷数量 |
| `--bugid` | | 否 | | 只分析指定缺陷 MD5 |
| `--skip-weakness` | | 否 | | 跳过的缺陷类型列表 |
| `--force-parse` | | 否 | | 强制重新解析源码 |

**三种使用方式：**

```bash
# 方式 A: 全流程（传统用法，向后兼容）
python3 Analysis.py --source <src> --report <xml> -o result.json

# 方式 B: 使用预生成的 SARIF（跳过 FormatConverter）
python3 Analysis.py --source <src> --sarif report.sarif -o result.json

# 方式 C: 使用预生成的摘要 + SARIF（跳过 Stage 1+2）
python3 Analysis.py --source <src> --summary func.json --sarif report.sarif -o result.json
```

**输出结果格式（analysis_result.json）：**

```json
{
  "results": [
    {
      "id": "bug_md5_hash",
      "weakness": "NPD_COMMON_S",
      "verdict": "true_positive",
      "confidence": 0.95,
      "confidence_pct": 95,
      "steps": [
        {"step": "understand_defect", "analysis": "...", "finding": "..."},
        {"step": "trace_path", "analysis": "...", "finding": "..."},
        {"step": "check_guards", "analysis": "...", "finding": "..."},
        {"step": "judgment", "analysis": "...", "finding": "..."}
      ],
      "fix_suggestion": "在解引用前添加空指针检查",
      "missing_info": "",
      "rounds_used": 1,
      "expanded": false
    }
  ],
  "errors": [],
  "_summary": {
    "total_processed": 10,
    "true_positives": 3,
    "false_positives": 7,
    "skipped": 0,
    "errors": 0,
    "avg_confidence_pct": 87,
    "round2_triggered": 0
  }
}
```

同时输出 CSV 文件（`<output>.csv`），字段：`id`, `weakness`, `verdict`, `confidence_pct`, `fix_suggestion`, `rounds_used`, `expanded`。

---

### 4.5 `agents/` — Pipeline Agent 层

5 阶段流水线，每个阶段由独立 Agent 执行：

| 阶段 | Agent | 输入 | 输出 |
|------|-------|------|------|
| 1 | `SourceParserAgent` | 源代码目录 | `function_summary.json` |
| 2 | `ReportParserAgent` | SAST 报告 | `Bug_Info` 列表 |
| 3 | `CodeSlicerAgent` | 摘要 + 缺陷列表 | 切片代码上下文 |
| 4 | `LLMAuditAgent` | 切片代码 + Prompt | 审计判定结果 |
| 5 | `ResultWriter` | 审计结果列表 | JSON + CSV 报告 |

`PipelineState`（`agents/base.py`）在各阶段间传递元数据和状态。

---

### 4.6 `AuditService/` — 审计服务

独立的审计服务模块，可通过 `python3 -m AuditService` 启动。

---

### 4.7 配置文件

| 文件 | 用途 |
|------|------|
| `llm.yaml` | 默认 LLM 配置文件 |
| `ds.yaml` / `flxa.yaml` | 模型配置文件（通过 `--model` 指定） |
| `rules.json` | 缺陷类型词典（规则ID → 名称 + 描述） |
| `prompts/analysis_all.txt` | 审计 Prompt 模板 |

**LLM 配置文件（YAML 格式），有 `openai_api_base` 用 OpenAI 接口，有 `anthropic_api_base` 用 Anthropic 接口：**

OpenAI 兼容接口：
```yaml
llm:
  model: "deepseek-v4-flash"
  openai_api_base: "https://api.deepseek.com/v1"
  api_key: "sk-xxx"
```

Anthropic 接口：
```yaml
llm:
  model: "claude-sonnet-4-6"
  anthropic_api_base: "https://ai.valiantsec.com/tbe/anthropic"
  api_key: "xxx"
```

通过 `--model` 指定配置文件路径（如 `--model flxa.yaml`）。不指定时默认使用 `llm.yaml`。

---

## 5. 完整数据流

```
                    ┌──────────────────────────┐
                    │    C/C++/Go/Python/Java   │
                    │       Source Code          │
                    └───────────┬──────────────┘
                                │
                    ┌───────────┴───────────┐
                    │  SourceSummarizer      │
                    │  (Tree-sitter/Doxygen) │
                    └───────────┬───────────┘
                                │
                    ┌───────────┴───────────┐
                    │ function_summary.json  │  ← 可缓存复用
                    └───────────┬───────────┘
                                │
              ┌─────────────────┼─────────────────┐
              │                 │                  │
              ▼                 ▼                  ▼
      ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
      │ SAST Report  │  │ Format       │  │ report.sarif │
      │ (XML/JSON)   │→ │ Converter    │→ │ (SARIF v2.1) │ ← 可缓存复用
      └──────────────┘  └──────────────┘  └──────┬───────┘
                                                  │
              ┌───────────────────────────────────┘
              │
              ▼
      ┌──────────────┐
      │  Analysis.py │  ← 读入 summary + SARIF
      │  5-Stage     │
      │  Pipeline    │
      └──────┬───────┘
             │
      ┌──────┴────────┐      ┌───────────────┐
      │ CodeSlicer    │ ←──  │ Summary JSON  │
      │ (代码切片)     │      │ (函数/结构体)  │
      └──────┬────────┘      └───────────────┘
             │
      ┌──────┴────────┐      ┌───────────────┐
      │ LLMAuditAgent │ ←──  │ prompts/      │
      │ (LLM 研判)     │      │ rules.json    │
      └──────┬────────┘      └───────────────┘
             │
      ┌──────┴────────┐
      │ ResultWriter  │
      │ (报告生成)     │
      └──────┬────────┘
             │
             ▼
   ┌─────────────────────┐
   │ analysis_result.json│
   │ analysis_result.csv │
   └─────────────────────┘
```

---

## 6. `rules.json` — 缺陷类型词典

包含 **68+ 种缺陷类型** 的中文名称和详细描述，例如：

| 规则ID | 中文名称 | 说明 |
|--------|---------|------|
| `NPD_COMMON_S` | 空指针解引用 | 解引用可能为空的指针 |
| `BUFFER_OVERRUN_S` | 缓冲区溢出 | 写入超出缓冲区边界 |
| `MEMLEAK_S` | 内存泄漏 | 动态分配的内存未释放 |
| `USE_AFTER_FREE_S` | 释放后使用 | 使用已释放的内存 |
| `RESOURCE_LEAK_S` | 资源泄漏 | 文件句柄等资源未关闭 |
| `BUFFER_SIZE_WARNING_S` | 缓冲区大小警告 | 缓冲区大小不匹配 |

---

## 7. 设计原则

参见 `CLAUDE.md`，核心原则：

- **规则驱动 > LLM 驱动**：流程控制由规则决定，LLM 只做分析/研判
- **独立模块零依赖**：SourceSummarizer、FormatConverter 可独立使用，不依赖 CodeAuditAgent 内部模块
- **中间产物可复用**：`function_summary.json` 和 `report.sarif` 可缓存，避免重复计算
- **不引入额外 LLM 交互**：能一次调用的不拆多次，能规则决策的不让 LLM 决策
