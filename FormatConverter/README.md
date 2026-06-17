# FormatConverter

独立的 SAST 报告格式转换服务。将任意静态分析工具的报告通过 **SARIF v2.1.0** 中间格式统一转换。

## 快速开始

```bash
# CLI 使用
python3 -m FormatConverter <report> --source-dir <source_dir> -o output.sarif

# 示例
python3 -m FormatConverter report.xml --source-dir ./source_code -o result.sarif
python3 -m FormatConverter coverity.json --source-dir ./source_code
```

## 作为库使用

```python
from FormatConverter import FormatConverter

fc = FormatConverter()
sarif = fc.convert("report.xml", "/path/to/source_code")

# 再用 tools.sarif_to_buginfo 做 SARIF → Bug_Info 映射（CodeAuditAgent 架构层）
from tools.sarif_to_buginfo import convert as sarif_to_buginfo
bug_infos = sarif_to_buginfo(sarif)
```

## 支持的报告格式

| 格式 ID | 识别规则 | 状态 |
|---|---|---|
| `codesense` | XML 根元素 `<UbiSec>` / `<BugCollection>`，或包含 `<Bug>` + `<TraceInfos>` | 已支持 |
| `coverity` | JSON 顶层 `"type": "Coverity issues"`，或文件名含 `coverity` | 已支持 |
| `klocwork` | JSON 数组元素含 `"code"` + `"taxonomies"` 字段，或文件名含 `klocwork` | 已支持 |
| `semgrep` | JSON 顶层含 `"results"` + `"errors"` 字段 | 识别预留 |

## 转换流水线

```
任意 SAST 报告
     │
     ▼
┌─────────────┐
│ Step 1: 检测 │── 规则匹配 → 文件名匹配 → LLM 兜底（可选）
│ format_id   │
└──────┬──────┘
       │
       ▼
┌─────────────┐
│ Step 2: 解析 │── 查找 converters/<format_id>_to_sarif.py
│ script_path │     [Demo] LLM 生成（可选）
└──────┬──────┘
       │
       ▼
┌─────────────┐
│ Step 3: 执行 │── subprocess 调用脚本
│ SARIF JSON  │     异常 → ConversionError
└─────────────┘

SARIF 后续映射（CodeAuditAgent 架构层）:
  tools/sarif_to_buginfo.py → Bug_Info[]
```

## 异常类型

| 异常 | 触发条件 | 说明 |
|---|---|---|
| `UnknownFormatError` | 格式检测失败且无 LLM | 报告路径不匹配任何已知格式 |
| `NoConverterError` | 无转换脚本且无 LLM | 格式已识别但缺少对应脚本 |
| `ConversionError` | 脚本执行失败或超时 | 脚本返回非零退出码或 30s 超时 |

ReportParserAgent 捕获所有异常后返回空 `bug_infos`，不中断流水线。

## 文件路径规范化

SAST 报告中的文件路径可能是绝对路径、相对路径、带特殊前缀或仅文件名。
`utils.normalize_path()` 按以下策略处理：

1. **绝对路径** — 去掉 `source_dir` 前缀
2. **`__src__code__/` 前缀** — CodeSense CDT 特有，提取后续路径
3. **项目名锚定** — 找到路径中的项目名，提取之后的部分
4. **相对路径** — 拼接 `source_dir` 验证存在
5. **裸文件名** — 遍历 `source_dir` 搜索

路径不存在的文件会被跳过并记录警告，不纳入 SARIF 输出。

## LLM 可选注入

核心路径无需 LLM。LLM 仅作为兜底策略：

```python
from FormatConverter import FormatConverter
from FormatConverter.llm import LLMClient

class MyLLM(LLMClient):
    def generate(self, prompt: str) -> str:
        return call_my_llm(prompt)

fc = FormatConverter(llm_client=MyLLM())
sarif = fc.convert("unknown_report.txt", "/src")
```

| LLM 使用场景 | 触发条件 |
|---|---|
| 格式识别 | 规则匹配失败 |
| 脚本生成（Demo） | 格式无预置脚本 |

## 添加新格式

1. 在 `FormatConverter/detector.py` 的 `_detect_xml()` 或 `_detect_json()` 中添加检测规则
2. 创建 `FormatConverter/converters/<format_id>_to_sarif.py`，遵循接口约定
3. 脚本接口：
   ```python
   # Usage: python <script> <report_path> --source-dir <source_dir>
   # Output: SARIF v2.1.0 JSON on stdout
   ```

## 目录结构

```
FormatConverter/
├── __init__.py            # 公开 API: FormatConverter, 异常类
├── __main__.py            # CLI 入口
├── converter.py           # FormatConverter 主类（编排层）
├── detector.py            # Step 1: 格式识别
├── resolver.py            # Step 2: 脚本匹配/生成
├── executor.py            # Step 3: subprocess 执行
├── llm.py                 # LLM 客户端接口
├── utils.py               # 共享工具（路径规范化）
└── converters/            # 转换脚本目录
    ├── codesense_to_sarif.py   # CodeSense XML → SARIF
    ├── coverity_to_sarif.py    # Coverity JSON → SARIF
    └── klocwork_to_sarif.py    # Klocwork JSON → SARIF
```

## 与 CodeAuditAgent 集成

`ReportParserAgent` 作为薄编排层调用 FormatConverter + sarif_to_buginfo：

```python
class ReportParserAgent(BaseAgent):
    def run(self) -> PipelineState:
        fc = FormatConverter()
        sarif = fc.convert(s.bug_report_path, s.source_dir)
        from tools.sarif_to_buginfo import convert as sarif_to_buginfo
        s.bug_infos = sarif_to_buginfo(sarif)
        s.bug_count = len(s.bug_infos)
        return s
```

## 独立使用

FormatConverter 可脱离 CodeAuditAgent 独立使用，只需复制 `FormatConverter/` 目录到任意项目。
