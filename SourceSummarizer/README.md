# SourceSummarizer

基于 tree-sitter 的源码结构摘要工具。读取源码目录，提取所有代码符号（函数、结构体、宏、全局变量等），输出 `function_summary.json`。

## 快速开始

```bash
# CLI
python -m SourceSummarizer /path/to/source_code -o function_summary.json

# 指定语言（默认自动检测）
python -m SourceSummarizer ./src --language c -o function_summary.json

# 强制重新解析（忽略缓存）
python -m SourceSummarizer ./src --force
```

## 作为库使用

```python
from SourceSummarizer import SourceSummarizer

ss = SourceSummarizer(backend="tree-sitter")
ss.summarize("/path/to/source_code", "function_summary.json")
```

## 输入

- **类型**: 源码目录
- **支持语言**: C, C++, Go, Python, Java
- **支持扩展名**: `.c`, `.h`, `.cpp`, `.hpp`, `.cc`, `.cxx`, `.go`, `.py`, `.java`
- **要求**: 目录内包含至少一个匹配扩展名的源文件

示例输入目录结构:

```
source_code/
└── merged_project/
    ├── array_search.c
    ├── auth_dispatch.c
    ├── ...
    └── session_manager.c
```

## 输出

### 文件: `function_summary.json`

顶层为 JSON Object，key 为源文件的**绝对路径**，value 为该文件中提取的符号列表（数组）。

```json
{
  "<absolute_path_to_source_file>": [
    { "type": "...", "name": "...", "start_line": N, "end_line": N, ... }
  ],
  ...
}
```

### 符号类型（`type` 字段）

| type | 含义 | 附加字段 |
|------|------|----------|
| `function_definition` | 函数定义 | `signature`, `return_type`, `parameters[]` |
| `declaration` | 全局变量声明 / 函数原型 | `var_type`, 可选 `signature` |
| `type_definition` | typedef 类型别名 | `underlying_type` |
| `preproc_def` | `#define` 宏常量 | `value` |
| `preproc_function_def` | `#define` 宏函数 | `parameters[]`, `value` |
| `struct_specifier` | struct 定义 | `fields[]`, 可选 `children[]` |
| `union_specifier` | union 定义 | `fields[]` |
| `enum_specifier` | enum 定义 | — |
| `class_specifier` | C++ class/struct | `children[]` |
| `namespace_definition` | C++ namespace | `children[]` |
| `template_declaration` | C++ template | `children[]` |
| `alias_declaration` | C++ `using` alias | — |
| `concept_definition` | C++20 concept | — |

### `function_definition` 结构

```json
{
  "type": "function_definition",
  "name": "<函数名>",
  "start_line": <定义起始行号>,
  "end_line": <函数体结束行号>,
  "signature": "<完整签名>",
  "return_type": "<返回值类型>",
  "parameters": [
    { "name": "<参数名>", "type": "<参数类型>" },
    ...
  ]
}
```

## 示例

### 输入: `merged_project/array_search.c`

```c
#define BUF_SIZE 10

typedef struct { int start; int end; int threshold; int mode; } SearchCfg;

static int jhash(int v) { ... }
static int do_cksum(int *buf, int len) { ... }
static int do_parse(const char *a) { ... }
static const char *do_grade(int g) { ... }
static int do_transform(int l, int h) { ... }

int oob010_main(int argc, char **argv) {
    int arr[BUF_SIZE];
    SearchCfg cfg;
    // ...
    cfg.start = 0; cfg.end = BUF_SIZE - 1;
    if (argc > 1) { cfg.mode = do_parse(argv[1]); }
    if (cfg.mode == 1) { cfg.end = BUF_SIZE; }  // src: 运算结果为10
    // ...
    int *p0 = arr;
    int *p1 = p0;
    int *p2 = p1;
    int *p3 = p2;
    int *ptr = p3;

    for (int pos = cfg.start; pos <= cfg.end; pos++) {
        if (ptr[pos] > cfg.threshold) ...  // sink: 索引为10,越界
    }
    return 0;
}
```

### 输出: `function_summary.json` (对应 `array_search.c` 部分)

```json
{
  "/abs/path/to/merged_project/array_search.c": [
    {
      "type": "preproc_def",
      "name": "BUF_SIZE",
      "start_line": 3,
      "end_line": 4,
      "value": "10"
    },
    {
      "type": "type_definition",
      "name": "SearchCfg",
      "start_line": 5,
      "end_line": 5,
      "underlying_type": "struct { int start; int end; int threshold; int mode; }"
    },
    {
      "type": "function_definition",
      "name": "jhash",
      "start_line": 7,
      "end_line": 18,
      "signature": "int jhash(int v)",
      "return_type": "int",
      "parameters": [{ "name": "v", "type": "int" }]
    },
    {
      "type": "function_definition",
      "name": "do_cksum",
      "start_line": 20,
      "end_line": 20,
      "signature": "int do_cksum(int *buf, int len)",
      "return_type": "int",
      "parameters": [
        { "name": "buf", "type": "int" },
        { "name": "len", "type": "int" }
      ]
    },
    {
      "type": "function_definition",
      "name": "do_parse",
      "start_line": 21,
      "end_line": 21,
      "signature": "int do_parse(const char *a)",
      "return_type": "int",
      "parameters": [{ "name": "a", "type": "char" }]
    },
    {
      "type": "function_definition",
      "name": "do_grade",
      "start_line": 22,
      "end_line": 22,
      "signature": "char do_grade(int g)",
      "return_type": "char",
      "parameters": [{ "name": "g", "type": "int" }]
    },
    {
      "type": "function_definition",
      "name": "do_transform",
      "start_line": 23,
      "end_line": 23,
      "signature": "int do_transform(int l, int h)",
      "return_type": "int",
      "parameters": [
        { "name": "l", "type": "int" },
        { "name": "h", "type": "int" }
      ]
    },
    {
      "type": "function_definition",
      "name": "oob010_main",
      "start_line": 25,
      "end_line": 74,
      "signature": "int oob010_main(int argc, char **argv)",
      "return_type": "int",
      "parameters": [
        { "name": "argc", "type": "int" },
        { "name": "argv", "type": "char" }
      ]
    }
  ]
}
```

> **说明**: 局部变量（如 `arr`, `cfg`, `p0`, `ptr` 等）不会被提取，SourceSummarizer 仅处理文件级/全局作用域的符号定义。

## 目录结构

```
SourceSummarizer/
├── __init__.py      # 公开 API: SourceSummarizer 类
├── __main__.py      # CLI 入口
├── treesitter.py    # tree-sitter 后端（主力）
└── doxygen.py       # doxygen 后端
```
