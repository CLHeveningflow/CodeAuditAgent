"""LLMAuditAgent — 阶段 4: LLM 安全审计

核心组件:
- LLMBackend: ChatOpenAI 薄封装，单轮调用
- PromptBuilder: 5 步推理链 + JSON Schema prompt 组装
- ResponseParser: JSON 解析 + fallback 正则提取
- ContextExpander: 规则驱动上下文扩展
- LLMAuditAgent: BaseAgent，置信度驱动升级 (Round 1 → Round 2)
"""

import json
import logging
import os
import re
import sys

from .base import BaseAgent, PipelineState
from tools.AuditResult import AuditResult, ReasoningStep
from tools.SlicedCode import SlicedCode

logger = logging.getLogger(__name__)

# ── 常量 ────────────────────────────────────────────────────────────────

MAX_AUDIT_ROUNDS = 2
CONFIDENCE_THRESHOLD = 60       # Round 1 置信度 < 此值时触发 Round 2
MAX_TOTAL_LINES = 200           # SlicedCode 总行数超过此值停止扩展
SKIP_WEAKNESS_DEFAULT = [
    'DANGERFUNC_POTENTIAL_S', 'PTR_FIXXEDADDR_PTR_S', 'REDUNDANT_GLOBAL_S',
    'UNUSED_VAR_S', 'UNUSED_ARG_S', 'WEAK_RAND_S',
    'SPECULATIVE_EXECUTION_DATA_LEAK_S', 'UNUSED_VALUE_S',
]


# ── LLM Backend ─────────────────────────────────────────────────────────

class LLMBackend:
    """ChatOpenAI 薄封装，单轮调用。

    api_base → base_url 兼容旧 llm.json 配置。
    """

    def __init__(self, model_config: dict):
        from langchain_openai import ChatOpenAI

        cfg = dict(model_config)
        if 'api_base' in cfg:
            cfg['base_url'] = cfg.pop('api_base')

        self.llm = ChatOpenAI(**cfg)

    def invoke(self, system_prompt: str, user_message: str) -> str:
        """单轮 LLM 调用。

        Args:
            system_prompt: 系统提示（设定角色和输出格式）。
            user_message: 用户消息（代码片段 + 缺陷描述）。

        Returns:
            LLM 响应的原始文本。
        """
        response = self.llm.invoke([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ])
        return response.content


# ── Prompt Builder ──────────────────────────────────────────────────────

class PromptBuilder:
    """Prompt 组装器：模板加载 + 5 步推理链 + JSON Schema 注入。"""

    def __init__(self, state: PipelineState):
        self.state = state
        self.skip_weakness = state.skip_weakness or SKIP_WEAKNESS_DEFAULT

    def load_base_prompt(self, base_dir: str) -> str:
        """从 prompts/ 目录加载模板。

        优先级: prompts/analysis_all.txt 存在 → 单文件模式
               否则 → 合并所有 .txt 文件
        """
        prompt_dir = os.path.join(base_dir, self.state.prompt_dir)

        if not os.path.exists(prompt_dir):
            return ""

        default_file = os.path.join(prompt_dir, "analysis_all.txt")
        if os.path.exists(default_file):
            prompt_files = [default_file]
        else:
            prompt_files = sorted([
                os.path.join(prompt_dir, f)
                for f in os.listdir(prompt_dir)
                if f.endswith(".txt")
            ])

        content = ""
        for pf in prompt_files:
            try:
                with open(pf, "r", encoding="utf-8") as f:
                    content += f.read() + "\n\n"
            except Exception as e:
                logger.warning(f"Failed to read prompt file {pf}: {e}")

        return content

    def build_audit_prompt(
        self,
        sliced_code: str,
        defect_desc: str,
        previous_result: AuditResult = None,
    ) -> str:
        """构建单次审计的 user message。

        Args:
            sliced_code: SlicedCode.to_prompt_text() 渲染的文本。
            defect_desc: 缺陷类型描述（中文）。
            previous_result: Round 2 时传入上一轮结果。
        """
        parts = [
            f"缺陷类型: {defect_desc}",
            "",
            "代码片段中，\"// trace\" 注释标注了缺陷报告中的执行路径。",
            "",
            "```",
            sliced_code,
            "```",
        ]

        if previous_result is not None:
            parts = [
                "【补充审计 — 上一轮分析置信度不足，现提供更多上下文】",
                "",
                f"上一轮判断: {previous_result.verdict}",
                f"上一轮置信度: {previous_result.confidence_pct}%",
                f"信息不足说明: {previous_result.missing_info}",
                "",
                "已补充更多代码上下文，请重新分析：",
                "",
            ] + parts

        return "\n".join(parts)

    def get_defect_description(self, weakness: str) -> str:
        """从 rules.json 查询缺陷类型中文描述。

        Returns: "缺陷类型名: 详细描述" 或仅 weakness ID (fallback)。
        """
        desc_list = self.state.weakness_des.get(weakness, [weakness])
        return ": ".join(desc_list) if isinstance(desc_list, list) else str(desc_list)

    def should_skip(self, weakness: str) -> bool:
        return weakness in self.skip_weakness


# ── Response Parser ─────────────────────────────────────────────────────

class ResponseParser:
    """LLM 响应解析器：JSON 优先，正则 fallback。

    JSON 解析支持两种形式：
    1. 纯 JSON: {"verdict": "...", ...}
    2. Markdown 包裹: ```json ... ```
    """

    _JSON_RE = re.compile(r'```(?:json)?\s*\n?(.*?)\n?```', re.DOTALL)

    def parse(self, raw: str) -> AuditResult:
        """解析 LLM 原始响应，构造 AuditResult。

        依次尝试：纯 JSON 解析 → Markdown code fence 提取 → {} 块提取。
        均失败时返回默认 AuditResult（verdict=false_positive, confidence=50%）。

        Args:
            raw: LLM 返回的原始文本。

        Returns:
            解析后的 AuditResult。
        """
        data = self._parse_json(raw)
        return self._build_result(data, raw)

    def _parse_json(self, raw: str) -> dict:
        # 尝试直接解析
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass

        # Markdown code fence fallback
        m = self._JSON_RE.search(raw)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass

        # 尝试找到第一个 { ... } 块
        start = raw.find('{')
        end = raw.rfind('}')
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                pass

        logger.warning("Failed to parse LLM response as JSON, returning empty result")
        return {}

    def _build_result(self, data: dict, raw: str) -> AuditResult:
        steps = []
        for s in data.get("steps", []):
            steps.append(ReasoningStep(
                step=s.get("step", ""),
                analysis=s.get("analysis", ""),
                finding=s.get("finding", ""),
            ))

        confidence = data.get("confidence", 50)
        if isinstance(confidence, (int, float)):
            confidence = float(confidence) / 100.0 if confidence > 1 else float(confidence)

        verdict = data.get("verdict", "false_positive")
        if verdict not in ("true_positive", "false_positive"):
            verdict = "false_positive"

        return AuditResult(
            bug_id="",
            weakness="",
            verdict=verdict,
            confidence=confidence,
            steps=steps,
            fix_suggestion=data.get("fix_suggestion", ""),
            missing_info=data.get("missing_info", ""),
            rounds_used=0,
            expanded=False,
            raw_response=raw,
        )


# ── Context Expander ────────────────────────────────────────────────────

class ContextExpander:
    """规则驱动上下文扩展。

    根据 LLM 返回的 missing_info 关键词匹配，决定扩展操作。
    没有扩展空间时返回 None。
    """

    # 关键词 → 扩展操作映射
    _FULL_FUNCTION_KW = ["定义", "声明", "函数体", "实现", "define", "declaration", "body"]
    _WINDOW_KW = ["上下文", "范围", "窗口", "调用", "callee", "caller", "前后", "附近"]

    def expand(self, sliced: SlicedCode, missing_info: str, file_lines_cache: dict = None) -> SlicedCode | None:
        """根据 missing_info 决定扩展策略，返回新 SlicedCode 或 None（无需/无法扩展）。"""
        if sliced.total_lines() >= MAX_TOTAL_LINES:
            logger.info("SlicedCode already at %d lines, skip expansion", sliced.total_lines())
            return None

        action = self._classify(missing_info)
        return self._apply(sliced, action, file_lines_cache)

    def _classify(self, missing_info: str) -> str:
        """关键词匹配 → 'full_function' | 'window'."""
        text = missing_info.lower()
        for kw in self._FULL_FUNCTION_KW:
            if kw.lower() in text:
                return "full_function"
        return "window"

    def _apply(self, sliced: SlicedCode, action: str, file_lines_cache: dict = None) -> SlicedCode | None:
        """执行扩展操作。优先 expand_to_full_function，否则 expand_window。

        遍历所有 context_window fragment，对第一个可扩展的进行操作。
        """
        for frag in sliced.fragments:
            if frag.fragment_kind != "context_window":
                continue
            if not frag.trace_refs:
                continue

            trace_idx = frag.trace_refs[0]

            if action == "full_function" and frag.struct_start_line > 0:
                expanded = sliced.expand_to_full_function(
                    trace_idx, file_lines_cache=file_lines_cache,
                )
                logger.info(
                    "Expanded to full_function for %s: %d → %d lines",
                    frag.structure_name or frag.file_path,
                    sliced.total_lines(),
                    expanded.total_lines(),
                )
                return expanded

        # fallback: expand_window
        for frag in sliced.fragments:
            if frag.fragment_kind != "context_window":
                continue
            if not frag.trace_refs:
                continue

            trace_idx = frag.trace_refs[0]
            expanded = sliced.expand_window(
                trace_idx, file_lines_cache=file_lines_cache,
                before=30, after=30,
            )
            if expanded.total_lines() > sliced.total_lines():
                logger.info(
                    "Expanded window: %d → %d lines",
                    sliced.total_lines(), expanded.total_lines(),
                )
                return expanded

        return None


# ── LLMAuditAgent ───────────────────────────────────────────────────────

class LLMAuditAgent(BaseAgent):
    """Stage 4: LLM 安全审计 Agent。

    对每个缺陷执行置信度驱动审计：
    - Round 1: 初始切片 → LLM 分析
    - confidence ≥ 60 → 接受
    - confidence < 60 → ContextExpander 扩展 → Round 2
    - Round 2 结果无条件接受

    Usage:
        agent = LLMAuditAgent(state)
        agent.run()  # 执行全部
        # 或逐条调用:
        result = agent.audit_one(bug_info, sliced)
    """

    def __init__(self, state: PipelineState):
        super().__init__(state)
        self._backend = None
        self.prompt_builder = PromptBuilder(state)
        self.parser = ResponseParser()
        self.expander = ContextExpander()
        self._results: list[AuditResult] = []
        self._base_dir = ""
        self._system_prompt = ""

    @property
    def backend(self):
        """延迟初始化 LLMBackend（prompt-only 模式不需要）。"""
        if self._backend is None:
            self._backend = LLMBackend(self.state.llm_model_config)
        return self._backend

    def _setup(self, slicer) -> None:
        """由 Orchestrator 注入 slicer 和预加载 system prompt。"""
        self._slicer = slicer
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._system_prompt = self.prompt_builder.load_base_prompt(base_dir)
        if not self._system_prompt:
            logger.warning("No prompt template loaded, LLM results may be poor")

    # ── 主入口 ──────────────────────────────────────────────────────────

    def run(self) -> PipelineState:
        """独立运行模式：自管理 slicer 和 result writer。"""
        from pathlib import Path

        from .code_slicer import CodeSlicerAgent
        from .report_generator import ResultWriter

        s = self.state
        slicer = CodeSlicerAgent(s)
        slicer.run()
        self._setup(slicer)

        writer = ResultWriter(Path(s.output_path))

        bug_infos = self._filter_bugs()
        logger.info("Processing %d bugs", len(bug_infos))

        for i, bug_info in enumerate(bug_infos):
            if self.prompt_builder.should_skip(bug_info.weak):
                writer.add_skip()
                continue

            s.processed_count += 1
            logger.info("[%d/%d] Bug %s (%s)",
                s.processed_count, len(bug_infos), bug_info.id, bug_info.weak)

            try:
                sliced = slicer.slice_bug(bug_info)
                result = self.audit_one(bug_info, sliced)
                self._results.append(result)
                writer.add(result)
            except Exception as e:
                logger.error("Error processing bug %s: %s", bug_info.id, e)
                writer.add_error(bug_info.id, str(e))

        writer.save()
        s.result_count = len(self._results)
        return s

    # ── 单缺陷审计 ─────────────────────────────────────────────────────

    def audit_one(
        self,
        bug_info,
        sliced: SlicedCode,
    ) -> AuditResult:
        """对单个缺陷执行置信度驱动审计。"""
        defect_desc = self.prompt_builder.get_defect_description(bug_info.weak)

        # Round 1
        result = self._call_llm(sliced, defect_desc)
        result.bug_id = bug_info.id
        result.weakness = bug_info.weak
        result.rounds_used = 1

        if result.confidence_pct >= CONFIDENCE_THRESHOLD:
            return result

        # Round 2: 扩展上下文
        if sliced.total_lines() >= MAX_TOTAL_LINES:
            logger.info(
                "Bug %s: confidence=%d but already at %d lines, accepting result",
                bug_info.id, result.confidence_pct, sliced.total_lines(),
            )
            return result

        logger.info(
            "Bug %s: confidence=%d < %d, expanding context for Round 2",
            bug_info.id, result.confidence_pct, CONFIDENCE_THRESHOLD,
        )

        expanded = self.expander.expand(sliced, result.missing_info,
                                         file_lines_cache=getattr(self, '_slicer', None) and self._slicer._file_cache)
        if expanded is None or expanded.total_lines() >= MAX_TOTAL_LINES:
            logger.info("Bug %s: cannot expand further, accepting Round 1 result", bug_info.id)
            return result

        result2 = self._call_llm(expanded, defect_desc, previous_result=result)
        result2.bug_id = bug_info.id
        result2.weakness = bug_info.weak
        result2.rounds_used = 2
        result2.expanded = True
        return result2

    # ── 内部方法 ────────────────────────────────────────────────────────

    def _call_llm(
        self,
        sliced: SlicedCode,
        defect_desc: str,
        previous_result: AuditResult = None,
    ) -> AuditResult:
        user_msg = self.prompt_builder.build_audit_prompt(
            sliced.to_prompt_text(), defect_desc,
            previous_result=previous_result,
        )
        raw = self.backend.invoke(self._system_prompt, user_msg)
        return self.parser.parse(raw)

    def _filter_bugs(self) -> list:
        s = self.state
        if s.bugid:
            bug_infos = [b for b in s.bug_infos if b.id == s.bugid]
            if not bug_infos:
                logger.warning("No bug found with ID: %s", s.bugid)
            return bug_infos
        bug_infos = s.bug_infos
        if s.limit:
            bug_infos = bug_infos[:s.limit]
        return bug_infos

    @property
    def results(self) -> list:
        return self._results
