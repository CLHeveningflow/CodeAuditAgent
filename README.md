# LLMSA — LLM-based Static Analysis Audit Tool

## 1. 项目概述

**LLMSA** (LLM-based Static Analysis) 是一个利用大语言模型对静态分析工具输出的缺陷报告进行自动审计的工具。其核心流程是：解析 C/C++ 源代码 → 运行 Doxygen 解析器提取函数信息 → 读取 CodeSense 等静态分析工具的 XML 缺陷报告 → 将缺陷相关的代码切片和缺陷类型组装成 Prompt → 调用 LLM 判断真报/误报并给出分析。

---

## 2. 架构总览

```
┌──────────────────────────────────────────────────────────────┐
│                      LLMSA 系统架构                           │
├──────────────────────────────────────────────────────────────┤
│                                                              │
│  ┌──────────────┐    ┌────────────────┐    ┌──────────────┐  │
│  │  parser_conv │───▶│  merged_parse  │◀───│  doxyparse   │  │
│  │ (Python CLI) │    │ (JSON 函数摘要) │    │  (C++ 工具)   │  │
│  └──────────────┘    └────────────────┘    └──────────────┘  │
│                              │                               │
│                              ▼                               │
│  ┌──────────────┐    ┌────────────────┐    ┌───────────────┐ │
│  │  CodeSense   │───▶│  Analysis.py   │───▶│   LLM API     │ │
│  │   (XML报告)   │    │  (主分析引擎)   │    │ (DeepSeek等)  │  │
│  └──────────────┘    └────────────────┘    └──────────────┘  │
│                              │                               │
│                              ▼                               │
│                       ┌──────────────┐                       │
│                       │ analysis_    │                       │
│                       │ result.json  │                       │
│                       │ (分析结果)    │                       │
│                       └──────────────┘                       │
│                                                              │
└──────────────────────────────────────────────────────────────┘
```

---

## 3. 模块详细说明

### 3.1 `parser_convert.py` — Doxygen 解析转换

**入口脚本**，负责：
1. 调用 `doxyparse` 工具对 C/C++ 源代码进行解析
2. 调用 `doxyparse-no-pre` 工具（无预处理版本）获得补充信息
3. 将两个工具的文本输出合并转换为结构化 JSON

**核心功能**：
| 功能 | 说明 |
|---|---|
| `run_doxyparse()` | 通过 subprocess 调用 doxyparse，输出文本到 `parse.txt` / `parsefun.txt` |
| `parse_text()` / `parse_lines()` | 递归解析 doxyparse 的缩进格式文本，转为嵌套 dict |
| `merge_convert()` | 将两个解析结果合并，补充缺失的 `defines` 定义 |

**CLI 命令示例**：
```
python parser_convert.py --dir <src_dir> --pt <doxyparse> --npt <doxyparse-no-pre> -o <output.json>
```

**PyInstaller 打包**：通过 `parser_convert.spec` 打包为独立可执行文件。

---

### 3.2 `tools/` — 工具库

#### 3.2.1 `DoxygenParser.py` — Doxygen 解析器封装

`DoxygenParser` 类，是 `parser_convert.py` 中逻辑的面向对象重构版本：

| 方法 | 功能 |
|---|---|
| `__init__(parser_path, no_pre_parser_path)` | 初始化两个 doxyparse 可执行文件路径 |
| `run_tool(tool_path, source_dir, output_file)` | 执行 doxyparse 工具，将输出写入文件 |
| `parse_text(text)` / `_parse_lines(lines, depth)` | 递归解析 doxyparse 文本格式 |
| `merge_data(main_data, supplement_data)` | 合并主解析器与无预处理解析器的结果 |
| `process(source_dir, output_json)` | 编排完整流程：运行→解析→合并→输出 JSON |

**解析输出 JSON 结构示例**：
```json
{
  "/path/to/file.c": {
    "file.c": {
      "defines": {
        "my_func(int)": {
          "type": "function",
          "line": "10",
          "protection": "public",
          "lines_of_code": "20",
          "parameters": "1",
          "uses": {
            "other_func": {"type": "function"}
          }
        }
      }
    }
  }
}
```

#### 3.2.2 `DetectInfo.py` — 数据结构定义

三个核心数据类：

| 类 | 字段 | 用途 |
|---|---|---|
| `Trace_Node` | `file`, `line`, `fun`, `info`, `inter` | 缺陷追踪路径中的单个节点 |
| `Slice` | `file_path`, `start_line`, `end_line` | 代码片段范围（文件中的行区间） |
| `Bug_Info` | `id`, `file_path`, `sink_start_line`, `sink_end_line`, `weak`, `info` | 单个缺陷的完整信息 |

#### 3.2.3 `ParseBugReport.py` — XML 缺陷报告解析

解析 CodeSense 等静态分析工具输出的 XML 格式缺陷报告：

| 方法 | 功能 |
|---|---|
| `parse_bug_info(bug)` | 解析单个 `<Bug>` XML 节点为 `Bug_Info` |
| `parse_bug_info_onetrace(xml_file)` | 解析整个 XML 文件，返回 `Bug_Info` 列表 |
| `parse_bug_info_by_id(xml_file, bug_id)` | 按 MD5 ID 查找并解析单个缺陷 |

**XML 结构关键字段映射**：
```
XML                                →  Bug_Info
Bug/@id                            →  id
Info/@file                         →  file_path
Info/@line                         →  sink_start_line
Rule/@weak                         →  weak
TraceInfos/TraceNode/Info          →  info (Trace_Node 列表)
```

#### 3.2.4 `TraceSlice.py` — 代码切片提取

从源代码文件中提取与缺陷追踪路径相关的代码片段：

| 方法 | 功能 |
|---|---|
| `getSourceCodeFromSlice(info_slice)` | 按 Slice（文件+行区间）读取源代码 |
| `getTraceFunFromBugInfo(bug_info, source_dirc)` | 从 Bug_Info 的追踪节点中提取 `(file_path, fun, line, info)` 列表 |
| `find_function_by_line(data, file_path, line)` | 在函数摘要 JSON 中按行号查找所属函数 |
| `get_slice_code(data, trace_nodes)` | **核心方法**：根据追踪节点列表，从函数摘要数据中找到每个节点所在的函数，提取函数完整代码，并在 `// trace` 注释处标记追踪点 |

**代码切片示例**：
```c
static void uncompress_addr(...) // trace 1: 函数第4个形参lladdr
{
  ...
  uip_ds6_set_addr_iid(ipaddr, lladdr); // trace 2: 读取变量lladdr的值
}
```

---

### 3.3 `llmtools/` — LLM 交互层

#### 3.3.1 `LLMModel.py` — 模型配置读取

从 `llm.json` 读取 LLM 模型配置：

| 方法 | 功能 |
|---|---|
| `get_model_info(provider_name)` | 返回 `{model, api_base, api_key}` |
| `get_openai_model_info(provider_name)` | 同上，但键名改为 OpenAI 兼容格式 |

**`llm.json` 支持的模型提供方**（6个）：
| 配置名 | 模型 | 备注 |
|---|---|---|
| DeepSeek | deepseek-chat | 默认DeepSeek模型 |
| Aliyun_Qwen | qwen2.5-coder-32b-instruct | 阿里云通义千问 |
| Aliyun_QwQ32B | qwq-32b-preview | 阿里云 QwQ 预览版 |
| SiliConflow_Qwen | Qwen/Qwen2.5-Coder-7B-Instruct | SiliconFlow 渠道 |
| flxa-test | trustoken_rt | 安全测试通道 |
| flxa-tbe-deepseek | deepseek | 中转代理通道 |
| test | minimax-91 | 测试通道 |

#### 3.3.2 `Agent.py` — 分析引擎（核心）

`BasicAssistant` 类，使用 **LangGraph** 构建 LLM 调用流程：

| 方法 | 功能 |
|---|---|
| `__init__(llm_openai_model, prompts_path, bug_report, weakness_des)` | 初始化 LLM、加载 Prompt 模板、解析缺陷报告 |
| `get_prompts(prompt_paths)` | 加载提示词文件，构建 `ChatPromptTemplate` |
| `send_message(message)` | 通过 LangGraph 状态图发送消息到 LLM |
| `clean_messages()` | 重置对话 ID（每次分析独立上下文） |
| `analysis(defect_type, code)` | 分析单个缺陷：传入缺陷类型和代码片段 |
| `analysis_all(source_dirc, function_summary, output_file, limit)` | **批量分析**：遍历所有缺陷，逐个提取切片 → 调用 LLM → 保存 JSON 结果 |

**默认跳过列表** (SKIP_WEAKNESS)：
```
DANGERFUNC_POTENTIAL_S, PTR_FIXXEDADDR_PTR_S, REDUNDANT_GLOBAL_S,
UNUSED_VAR_S, UNUSED_ARG_S, WEAK_RAND_S, SPECULATIVE_EXECUTION_DATA_LEAK_S,
UNUSED_VALUE_S
```

**LangGraph 工作流**：
```
START → model (call_model_with_prompts) → END
```

---

### 3.4 `Analysis.py` — CLI 主入口

**主分析入口脚本**，支持两种操作模式：

#### 模式 1：`assistant`（默认）
完整的分析流程：
1. 加载 `llm.json`（LLM 配置）和 `rules.json`（缺陷类型描述）
2. 必要时运行 DoxygenParser 解析源代码
3. 初始化 BasicAssistant
4. 调用 `analysis_all()` 进行批量分析
5. 输出结果到 JSON 文件

#### 模式 2：`prompt`
仅生成 Prompt 文本，不调用 LLM API：
1. 加载 parser 输出和缺陷报告
2. 遍历每个缺陷，组装完整 Prompt
3. 输出到文件或 stdout

**CLI 参数**：

| 参数 | 缩写 | 说明 |
|---|---|---|
| `--mode` | `-m` | 操作模式：`assistant` / `prompt` |
| `--source` | `-c` | **必填**：源代码目录路径 |
| `--report` | `-x` | **必填**：缺陷报告 XML 文件路径 |
| `--output` | `-o` | 输出文件（默认：`analysis_result.json`） |
| `--parser-output` | `-s` | 函数摘要 JSON 文件（默认：`function_summary.json`） |
| `--doxyparse` | | doxyparse 可执行文件路径 |
| `--doxyparse-nopre` | | doxyparse-no-pre 可执行文件路径 |
| `--force-parse` | | 强制重新解析源代码 |
| `--model` | | 模型配置名（默认：`DeepSeek`） |
| `--prompt-dir` | | Prompt 文件目录（默认：`prompt`） |
| `--limit` | | 限制分析的缺陷数量 |
| `--skip-weakness` | | 跳过的缺陷类型列表 |
| `--bugid` | | 只分析指定 MD5 ID 的缺陷 |

---

### 3.5 `chatbot.py` — 独立聊天机器人

独立的 LangGraph 聊天机器人，支持通过命令行对话：

| 功能 | 说明 |
|---|---|
| 框架 | LangGraph + LangChain |
| 模型来源 | 从 `llm.json` 读取配置 |
| 交互 | 标准输入循环，输入 `quit`/`exit`/`q` 退出 |
| CLI 参数 | `--model` 选择模型（默认：DeepSeek） |

---

### 3.6 `scriptxlsx.py` — Excel 规则导入工具

将 Excel 模板 (`Saga全量模板.xlsx`) 中的静态分析规则列表转换为 `rules.json`：

| 功能 | 说明 |
|---|---|
| 输入 | `Saga全量模板.xlsx`，sheet：`深度分析（SAGA）全量模板` |
| 提取列 | 规则ID、规则名称、规则描述 |
| 输出 | `rules.json`（key 为规则ID，value 为 `[规则名称, 规则描述]`） |

---

### 3.7 `rules.json` — 缺陷类型词典

包含 **68+ 种缺陷类型** 的中文名称和详细描述，例如：
| 规则ID | 中文名称 | 场景 |
|---|---|---|
| NPD_COMMON_S | 空指针解引用 | 解引用空指针 |
| BUFFER_SIZE_WARNING_S | 缓冲区大小警告 | 缓冲区大小不匹配 |
| BUFFER_OVERRUN_S | 缓冲区溢出 | 写入超出缓冲区边界 |
| MEMLEAK_S | 内存泄漏 | 动态内存未释放 |
| USE_AFTER_FREE_S | 使用释放后内存 | Use-After-Free |
| RESOURCE_LEAK_S | 资源泄漏 | 文件句柄等未关闭 |

---

### 3.8 `prompts/analysis_all.txt` — 分析提示词

指导 LLM 完成以下任务的系统级提示词：
1. **真报/误报判断**：根据代码片段（含 `// trace` 追踪标记）判断缺陷是否成立
2. **真报分析**：输出缺陷类型 → 真实性判断 → 缺陷原因 → 修复建议 → 修改后代码
3. **误报分析**：输出缺陷类型 → 真实性判断 → 误报原因

**输出格式**（Markdown 结构）：
```markdown
## 缺陷类型
[缺陷类型名]

## 缺陷真实性判断
[存在缺陷 / 误报]

## 缺陷解释 / 误报解释
[详细分析]

## 修复建议（仅真报）

## 修改后代码（仅真报）
```

---

### 3.9 运行脚本

#### `run.sh` — Linux 运行脚本
```bash
# 步骤1：解析源代码
python parser_convert.py --dir <src> --pt <doxyparse> --npt <doxyparse-no-pre> -o merged_parse.json

# 步骤2：分析缺陷
python Analysis.py -c <src> -s merged_parse.json -b <checker> -x <report.xml> -id <bug_id> -prompt <prompt_dir>
```

#### `mac_run.sh` — macOS 运行脚本
支持两个子命令：
- `./mac_run.sh parser <testcase_dir>` — 运行解析器
- `./mac_run.sh prompt <testcase_dir>` — 运行分析（仅 prompt 模式）

---

### 3.10 测试与打包

| 文件 | 说明 |
|---|---|
| `test_doxygen_parser.py` | DoxygenParser 单元测试（测试 parse_text 和 merge_data） |
| `testcase/ampm/` | 测试用例：Saga AMPM 固件代码 + `result.xml` 缺陷报告 |
| `testcase/func_ampm.json` | 预生成的 AM PM 函数摘要 JSON（11万+行） |
| `Analysis.spec` | PyInstaller 打包配置 → 生成 `build/Analysis/` |
| `parser_convert.spec` | PyInstaller 打包配置 → 生成 `build/parser_convert/` |

---

### 3.11 OpenSpec 集成

| 文件 | 说明 |
|---|---|
| `openspec/config.yaml` | 配置为 `schema: spec-driven` |
| `openspec/changes/archive/` | 已归档的变更记录 |
| `openspec/specs/` | 功能规范目录（当前为空） |
| `.opencode/commands/` | OpenSpec 自定义命令（opsx-apply / explore / propose / archive） |
| `.opencode/skills/` | OpenSpec Skills 定义 |

---

## 4. 完整数据流

```
                     ┌─────────────────────────────┐
                     │     C/C++ Source Code        │
                     └──────────┬──────────────────┘
                                │
                    ┌───────────┴───────────┐
                    │   doxyparse (2次)      │
                    │   + / no-pre           │
                    └───────────┬───────────┘
                                │ 文本输出
                    ┌───────────┴───────────┐
                    │  parser_convert.py     │
                    │  → merged_parse.json   │
                    └───────────┬───────────┘
                                │
              ┌─────────────────┼─────────────────┐
              │                 │                  │
              ▼                 ▼                  ▼
      ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
      │ CodeSense    │  │ merged_      │  │ rules.json   │
      │ result.xml   │  │ parse.json   │  │ (缺陷类型词典)│
      └──────┬───────┘  └──────┬───────┘  └──────┬───────┘
             │                 │                  │
             └─────────┬───────┴──────────────────┘
                       │
              ┌────────┴────────┐
              │  Analysis.py    │
              │  (BasicAssistant)│
              └────────┬────────┘
                       │
              ┌────────┴────────┐
              │  LLM (DeepSeek  │
              │   等)            │
              └────────┬────────┘
                       │
              ┌────────┴────────┐
              │ analysis_       │
              │ result.json     │
              │ (真报/误报判断)  │
              └─────────────────┘
```

---

## 5. 核心设计特点

| 特性 | 说明 |
|---|---|
| **代码切片** | 根据追踪路径自动提取相关函数完整代码，用 `// trace N` 标记执行路径 |
| **LLM 驱动** | 利用大语言模型的代码理解能力替代人工审计 |
| **批量处理** | 支持一次处理整个缺陷报告中的所有缺陷 |
| **跳过机制** | 可配置跳过特定类型缺陷（如未使用变量等低价值项） |
| **增量解析** | 解析结果可缓存复用，支持 `--force-parse` 强制刷新 |
| **双解析器合并** | 同时使用 doxyparse（预处理后）和 doxyparse-no-pre（无预处理），合并互补信息 |
