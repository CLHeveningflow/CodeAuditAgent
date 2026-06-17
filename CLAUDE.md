# CodeAuditAgent 项目编码规范

## 注释与文档

### 公开 API

公开函数、类、方法使用 **Google 风格 docstring**，包含参数、返回值、功能介绍：

```python
def foo(a: int, b: str) -> bool:
    """判断 xxx 条件是否满足。

    Args:
        a: 输入数值。
        b: 输入字符串。

    Returns:
        True 表示条件满足。
    """
```

- 简单的 property / getter / setter 不需要 docstring
- 类和模块级 docstring 需要一句话说明用途

### 内部函数

私有函数（`_` 前缀）不需要 docstring。代码本身应通过命名自解释。

### 行内注释

默认不加注释。只在以下情况使用行内注释：
- 非显而易见的约束或边界条件
- 特定 bug 的 workaround
- 会让读者意外的行为

注释说明 **WHY**，不描述 **WHAT**（WHAT 通过函数和变量名自解释）。

## 架构约定

### 模块分层

```
SourceSummarizer/   # 独立模块：源码 → function_summary.json (零 CodeAuditAgent 依赖)
FormatConverter/    # 独立模块：SAST报告 → SARIF (零 CodeAuditAgent 依赖)
tools/              # 共享数据模型和工具函数
agents/             # Pipeline Agent 层（调上面两个独立模块）
llmtools/           # LLM 基础设施
```

### Agent 模式

所有 Agent 继承 `BaseAgent`，遵循最小生命周期：
- `__init__(state: PipelineState)` — 接收流水线状态
- `run() -> PipelineState` — 执行阶段，返回修改后的状态

### 独立模块模式

独立模块（SourceSummarizer, FormatConverter）：
- `__init__.py` — 公开 API（一个主类）
- `__main__.py` — CLI 入口 (`python -m ModuleName ...`)
- 零 CodeAuditAgent 依赖，纯文件进/文件出

## 数据格式约定

### 规则模板 (`config/rules.json`)

以规则 ID 为 key，值为包含以下字段的字典：

```json
{
  "CHROOT": {
    "规则名称": "不安全的 chroot",
    "规则描述": "在应用程序调用chroot()方法后...",
    "漏洞与风险": "攻击者可能利用这个漏洞...",
    "缓解和预防措施": "在调用chroot方法后立即调用chdir方法..."
  }
}
```

| 字段 | 说明 |
|------|------|
| 规则名称 | 规则的中文名称 |
| 规则描述 | 缺陷的详细描述 |
| 漏洞与风险 | 该缺陷可能造成的安全风险 |
| 缓解和预防措施 | 修复或预防该缺陷的方法 |

## 设计原则

- **规则驱动 > LLM 驱动**：流程控制由规则决定，LLM 只做分析/研判
- **不引入额外的 LLM 交互**：能一次调用的不拆多次，能规则决策的不让 LLM 决策
- **三行相同代码不急于抽象**：等模式稳定再提取
- **不做过度设计**：不为假设的未来需求写代码
