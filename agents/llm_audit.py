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
import time

from .base import BaseAgent, PipelineState
from tools.AuditResult import AuditResult, ReasoningStep
from tools.SlicedCode import SlicedCode

logger = logging.getLogger(__name__)

# ── 常量 ────────────────────────────────────────────────────────────────

MAX_AUDIT_ROUNDS = 2
CONFIDENCE_THRESHOLD = 60       # Round 1 置信度 < 此值时触发 Round 2
MAX_TOTAL_LINES = 200           # SlicedCode 总行数超过此值停止扩展


def _get_skip_list(weakness_des: dict, override: list | None = None) -> list:
    """从规则模板中提取需要跳过的规则 ID 列表。

    优先使用 override 显式列表；否则扫描 weakness_des 中 skip=true 的条目。
    """
    if override:
        return override
    return [k for k, v in weakness_des.items() if isinstance(v, dict) and v.get("skip")]


# ── LLM Backend ─────────────────────────────────────────────────────────

class LLMBackend:
    """LLM 薄封装，单轮调用。支持 OpenAI 兼容接口和 Anthropic。

    --model yaml 配置格式 (llm: 嵌套键, 有 openai_api_base 用 OpenAI 接口, 有 anthropic_api_base 用 Anthropic 接口):
        llm:
          model: "deepseek-v4-flash"
          openai_api_base: "https://api.deepseek.com/v1"
          api_key: "..."

        llm:
          model: "claude-sonnet-4-6"
          anthropic_api_base: "https://ai.valiantsec.com/tbe/anthropic"
          api_key: "..."
"""

    def __init__(self, model_config: dict):
        cfg = dict(model_config)
        provider = cfg.pop("provider", "openai")

        if provider == "anthropic":
            from langchain_anthropic import ChatAnthropic
            if "api_base" in cfg:
                cfg["base_url"] = cfg.pop("api_base")
            self.llm = ChatAnthropic(**cfg)
        else:
            from langchain_openai import ChatOpenAI
            if "api_base" in cfg:
                cfg["base_url"] = cfg.pop("api_base")
            self.llm = ChatOpenAI(**cfg)

    def invoke(self, system_prompt: str, user_message: str) -> str:
        """单轮 LLM 调用。

        Args:
            system_prompt: 系统提示（设定角色和输出格式）。
            user_message: 用户消息（代码片段 + 缺陷描述）。

        Returns:
            LLM 响应的原始文本。
        """
        model = getattr(self.llm, 'model_name', '') or getattr(self.llm, 'model', 'unknown')
        logger.debug("LLM call [model=%s]:\n%s", model, user_message)
        start = time.time()
        response = self.llm.invoke([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ])
        elapsed = time.time() - start

        usage = getattr(response, 'usage_metadata', None) or {}
        in_tok = usage.get('input_tokens', '?')
        out_tok = usage.get('output_tokens', '?')
        total = usage.get('total_tokens', '?')
        logger.info("LLM response: %.1fs, tokens(in=%s, out=%s, total=%s)",
                    elapsed, in_tok, out_tok, total)
        return response.content


# ── Prompt Builder ──────────────────────────────────────────────────────

class PromptBuilder:
    """Prompt 组装器：模板加载 + 5 步推理链 + JSON Schema 注入。"""

    def __init__(self, state: PipelineState):
        self.state = state
        self.skip_weakness = _get_skip_list(state.weakness_des, state.skip_weakness)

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
        weakness: str = "",
        previous_result: AuditResult = None,
        include_fix_instruction: bool = False,
    ) -> str:
        """构建单次审计的 user message。

        缺陷背景信息已由 AuditService 注入系统提示词，此处仅携带
        缺陷 ID 和代码切片。

        Args:
            sliced_code: SlicedCode.to_prompt_text() 渲染的文本。
            weakness: 缺陷规则 ID，仅用于标识。
            previous_result: Round 2 时传入上一轮结果。
            include_fix_instruction: 为 True 时在 prompt 中追加修复建议请求。
        """
        parts = [
            f"缺陷ID: {weakness}",
            "",
            "代码片段中，\"// trace\" 注释标注了缺陷报告中的执行路径。",
            "",
            "```",
            sliced_code,
            "```",
        ]

        if include_fix_instruction:
            parts.extend([
                "",
                "在 JSON 输出中额外增加 \"fix_suggestion\" 字段：",
                "- 正报时：给出具体的代码修复建议（文字描述即可，不需要完整的修复代码）",
                "- 误报时：设为空字符串",
            ])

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
        """从规则模板查询缺陷类型中文描述。

        规则模板格式: {"CHROOT": {"规则名称": "...", "规则描述": "...", ...}}

        Returns: "规则名称: 规则描述" 或仅 weakness ID (fallback)。
        """
        entry = self.state.weakness_des.get(weakness)
        if isinstance(entry, dict):
            name = entry.get("规则名称", weakness)
            desc = entry.get("规则描述", "")
            risk = entry.get("漏洞与风险", "")
            mitigation = entry.get("缓解和预防措施", "")
            parts = [f"{name}: {desc}"] if desc else [name]
            if risk:
                parts.append(f"漏洞与风险: {risk}")
            if mitigation:
                parts.append(f"缓解和预防措施: {mitigation}")
            return "\n".join(parts)
        # Compat: old list format ["名称", "描述"]
        if isinstance(entry, list):
            return ": ".join(entry)
        return str(weakness)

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
            fix_suggestion=data.get("fix_suggestion", ""),  # 来自 audit LLM 的文字建议，后续由 _generate_fix 转为结构化 dict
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
        self._base_dir = ""
        self._system_prompt = ""

    def run(self) -> PipelineState:
        """Standalone not supported — use orchestrator or AuditService instead."""
        raise NotImplementedError(
            "LLMAuditAgent is a per-bug service object. Use AnalysisOrchestrator "
            "for the full pipeline or AuditService for standalone audit."
        )

