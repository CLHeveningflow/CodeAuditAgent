"""Stage 4 审计结果数据模型

AuditResult: LLM 审计的完整输出，包含 verdict、confidence、推理链。
ReasoningStep: 单个推理步骤（5 步推理链的原子单位）。
"""

from dataclasses import dataclass, field


@dataclass
class ReasoningStep:
    """5 步推理链中的单个步骤。

    step 标识步骤类型，analysis 为详细分析，finding 为一句话关键发现。
    """
    step: str           # "understand_defect" | "trace_path" | "check_guards" | "judgment"
    analysis: str       # 该步骤的详细分析文本
    finding: str        # 关键发现（一句话总结）


@dataclass
class AuditResult:
    """一个缺陷的完整 LLM 审计结果。

    verdict 强制二分类（true_positive / false_positive），
    不确定性由 confidence (0.0-1.0) 表达。
    """
    bug_id: str
    weakness: str
    verdict: str            # "true_positive" | "false_positive"
    confidence: float       # 0.0 - 1.0
    steps: list = field(default_factory=list)       # list[ReasoningStep]
    fix_suggestion: dict | None = None              # 正报: {suggestion, changes:[{start_line, end_line, original_code, fixed_code, explanation}]}；误报: None
    missing_info: str = ""                          # 置信度不足时说明缺什么信息
    rounds_used: int = 1                            # LLM 调用次数
    expanded: bool = False                          # 是否触发上下文扩展
    raw_response: str = ""                          # LLM 原始响应（调试用）
    source_file: str = ""                           # 切片代码所在源文件路径
    source_line_start: int = 0                      # 切片代码起始行号
    source_line_end: int = 0                        # 切片代码结束行号
    slice_code: str = ""                            # 带 trace 标注的代码切片文本

    @property
    def is_true_positive(self) -> bool:
        return self.verdict == "true_positive"

    @property
    def confidence_pct(self) -> int:
        """置信度百分比（整数），便于阈值比较。"""
        return round(self.confidence * 100)

    def to_dict(self) -> dict:
        """转为旧格式兼容 dict，用于 ReportGenerator 和 JSON 输出。"""
        fs = self.fix_suggestion
        if isinstance(fs, dict):
            suggestion_text = fs.get("suggestion", "")
            changes = fs.get("changes", [])
            fix_code = changes[0].get("fixed_code", "") if changes else ""
        else:
            suggestion_text = ""
            fix_code = ""
        return {
            "id": self.bug_id,
            "weakness": self.weakness,
            "verdict": self.verdict,
            "confidence": self.confidence,
            "confidence_pct": self.confidence_pct,
            "steps": [
                {"step": s.step, "analysis": s.analysis, "finding": s.finding}
                for s in self.steps
            ],
            "fix_suggestion": self.fix_suggestion,
            "missing_info": self.missing_info,
            "rounds_used": self.rounds_used,
            "expanded": self.expanded,
            "source_file": self.source_file,
            "source_line_start": self.source_line_start,
            "source_line_end": self.source_line_end,
            "slice_code": self.slice_code,
        }
