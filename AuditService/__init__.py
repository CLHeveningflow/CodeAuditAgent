"""AuditService — 独立 LLM 安全审计服务

给定源码 + 代码摘要 + 缺陷信息，执行置信度驱动双轮审计，
返回结构化 AuditResult。

Usage:
    from AuditService import AuditConfig, AuditService

    config = AuditConfig(
        source_dir=Path("src/"),
        summary_path=Path("function_summary.json"),
        prompt_dir=Path("prompts/"),
        model_config={"model": "...", "api_base": "...", "api_key": "..."},
        weakness_des={...},
    )
    service = AuditService(config)
    result = service.audit(bug_info)  # AuditResult
"""

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from agents.base import PipelineState
from agents.code_slicer import CodeSlicerAgent
from agents.llm_audit import (
    LLMBackend, PromptBuilder, ResponseParser, ContextExpander,
    MAX_AUDIT_ROUNDS, CONFIDENCE_THRESHOLD, MAX_TOTAL_LINES,
    _get_skip_list,
)
from tools.AuditResult import AuditResult
from tools.BugCache import BugCache
from tools.DetectInfo import Bug_Info

logger = logging.getLogger(__name__)


@dataclass
class AuditConfig:
    """审计服务配置。

    Attributes:
        source_dir: 源码根目录。
        summary_path: Tree-sitter function_summary.json 路径。
        prompt_dir: 包含 analysis_all.txt 的 prompts/ 目录。
        model_config: LLM 配置 dict (model, api_base, api_key)。
        weakness_des: 规则模板内容，规则ID → {规则名称, 规则描述, 漏洞与风险, 缓解和预防措施}。
        skip_weakness: 跳过的缺陷类型列表，默认从 weakness_des 中 skip=true 的条目读取。
    """
    source_dir: Path
    summary_path: Path
    prompt_dir: Path
    model_config: dict
    weakness_des: dict
    skip_weakness: list | None = None
    enable_fix: bool = False


class AuditService:
    """LLM 安全审计服务。

    封装 CodeSlicer + LLMBackend + PromptBuilder + ContextExpander，
    提供单条审计接口 audit(bug_info) → AuditResult。
    """

    def __init__(self, config: AuditConfig, cache: BugCache | None = None):
        self._config = config
        self._cache = cache

        state = PipelineState(
            source_dir=str(config.source_dir),
            parser_output_path=str(config.summary_path),
            prompt_dir=str(config.prompt_dir),
            llm_model_config=config.model_config,
            weakness_des=config.weakness_des,
            skip_weakness=config.skip_weakness or [],
        )

        # ── Slicer ──
        self._slicer = CodeSlicerAgent(state)
        self._slicer.run()

        # ── LLM 组件 ──
        if config.model_config:
            self._backend = LLMBackend(config.model_config)
        else:
            self._backend = None
        self._prompt_builder = PromptBuilder(state)
        self._parser = ResponseParser()
        self._expander = ContextExpander()

        # ── System prompts ──
        self._rule_prompts: dict[str, str] = {}
        self._default_prompt = ""

        for prompt_file in config.prompt_dir.glob("analysis_*.txt"):
            content = prompt_file.read_text(encoding="utf-8")
            if prompt_file.stem == "analysis_all":
                self._default_prompt = content
            else:
                rule_id = prompt_file.stem[len("analysis_"):]
                self._rule_prompts[rule_id] = content

        if not self._default_prompt:
            logger.warning("Default system prompt not found: %s",
                           config.prompt_dir / "analysis_all.txt")

        fix_prompt_path = config.prompt_dir / "fix_code.txt"
        if fix_prompt_path.exists():
            self._fix_system_prompt = fix_prompt_path.read_text(encoding="utf-8")
        else:
            self._fix_system_prompt = ""
            logger.info("Fix code prompt not found: %s, fix generation disabled", fix_prompt_path)

        self._skip = _get_skip_list(config.weakness_des, config.skip_weakness)
        self._enable_fix = config.enable_fix

    # ── 公开 API ──────────────────────────────────────────────────────

    def audit(self, bug_info: Bug_Info) -> AuditResult:
        """审计单个缺陷。

        内部执行切片 → Round 1 LLM 分析 → (可选) Round 2 上下文扩展。
        已缓存的结果直接返回，跳过 LLM 调用。

        Args:
            bug_info: 待审计的缺陷信息。

        Returns:
            结构化审计结果，含 verdict, confidence, steps 等。
        """
        system_prompt = self._get_system_prompt(bug_info.weak)
        if not system_prompt:
            raise RuntimeError("System prompt not loaded, cannot audit")

        # ── 缓存命中 ──
        if self._cache:
            cached = self._cache.get(bug_info.id)
            if cached:
                logger.info("Bug %s: cache hit (verdict=%s, confidence=%d%%), skipping LLM audit",
                            bug_info.id, cached.verdict, cached.confidence_pct)
                return cached

        sliced = self._slicer.slice_bug(bug_info)
        defect_desc = self._prompt_builder.get_defect_description(bug_info.weak)

        # Round 1
        result = self._call_llm(sliced, bug_info.weak, system_prompt,
                                enable_fix=self._enable_fix)
        result.bug_id = bug_info.id
        result.weakness = bug_info.weak
        result.rounds_used = 1
        self._set_position(result, sliced)

        if result.confidence_pct >= CONFIDENCE_THRESHOLD:
            self._finalize_result(result, sliced, defect_desc)
            self._cache_put(result)
            return result

        # Round 2: 上下文扩展
        if sliced.total_lines() >= MAX_TOTAL_LINES:
            logger.info(
                "Bug %s: confidence=%d but already at %d lines, accepting result",
                bug_info.id, result.confidence_pct, sliced.total_lines(),
            )
            self._finalize_result(result, sliced, defect_desc)
            self._cache_put(result)
            return result

        logger.info(
            "Bug %s: confidence=%d < %d, expanding context for Round 2",
            bug_info.id, result.confidence_pct, CONFIDENCE_THRESHOLD,
        )

        expanded = self._expander.expand(
            sliced, result.missing_info,
            file_lines_cache=self._slicer._file_cache,
        )
        if expanded is None or expanded.total_lines() >= MAX_TOTAL_LINES:
            logger.info("Bug %s: cannot expand further, accepting Round 1 result", bug_info.id)
            self._finalize_result(result, sliced, defect_desc)
            self._cache_put(result)
            return result

        result2 = self._call_llm(expanded, bug_info.weak, system_prompt,
                                 previous_result=result, enable_fix=self._enable_fix)
        result2.bug_id = bug_info.id
        result2.weakness = bug_info.weak
        result2.rounds_used = 2
        result2.expanded = True
        self._set_position(result2, expanded)
        self._finalize_result(result2, expanded, defect_desc)
        self._cache_put(result2)
        return result2

    def audit_skip(self, bug_info: Bug_Info) -> AuditResult:
        """对跳过规则执行切片并直接标记为正报，不调用 LLM。

        Args:
            bug_info: 待处理的缺陷信息。

        Returns:
            标记为 true_positive 的审计结果，confidence=1.0。
        """
        sliced = self._slicer.slice_bug(bug_info)
        result = AuditResult(
            bug_id=bug_info.id,
            weakness=bug_info.weak,
            verdict="true_positive",
            confidence=1.0,
            steps=[],
            fix_suggestion=None,
            missing_info="",
            raw_response="",
        )
        self._set_position(result, sliced)
        defect_desc = self._prompt_builder.get_defect_description(bug_info.weak)
        self._finalize_result(result, sliced, defect_desc)
        return result

    def _get_system_prompt(self, weakness: str) -> str:
        """按规则 ID 选择专用系统提示词，未匹配时 fallback 到通用提示词。"""
        return self._rule_prompts.get(weakness, self._default_prompt)

    def should_skip(self, weakness: str) -> bool:
        """检查缺陷类型是否在跳过列表中。"""
        return weakness in self._skip

    def generate_prompt(self, bug_info: Bug_Info) -> str:
        """生成单个缺陷的审计 prompt，不调用 LLM。

        Args:
            bug_info: 待审计的缺陷信息。

        Returns:
            拼接好的 system prompt + user message 字符串。
        """
        sliced = self._slicer.slice_bug(bug_info)
        user_msg = self._prompt_builder.build_audit_prompt(
            sliced.to_prompt_text(), bug_info.weak,
        )
        return f"--- Bug ID: {bug_info.id} ---\n{self._get_system_prompt(bug_info.weak)}\n\n{user_msg}"

    # ── 内部方法 ──────────────────────────────────────────────────────

    def _finalize_result(self, result: AuditResult, sliced, defect_desc: str) -> None:
        """根据 enable_fix 决定修复建议策略。

        - enable_fix ON + TP: 调用独立 LLM 生成结构化修复代码
        - enable_fix OFF: 保留审计 LLM 的文字建议（已在 user prompt 中请求）
        - FP: fix_suggestion 置为 None
        """
        if not result.is_true_positive:
            result.fix_suggestion = None
            return

        if self._enable_fix and self._fix_system_prompt and self._backend:
            result.fix_suggestion = self._generate_fix(sliced, defect_desc)
        elif not self._enable_fix:
            pass  # 保留审计 LLM 的文字建议
        else:
            result.fix_suggestion = None

    def _generate_fix(self, sliced, defect_desc: str) -> dict:
        """调用修复 LLM，生成结构化修复建议。

        Args:
            sliced: SlicedCode 对象。
            defect_desc: 缺陷类型描述。

        Returns:
            {"suggestion": str, "changes": [{start_line, end_line, original_code, fixed_code, explanation}]}
        """
        user_msg = (
            f"缺陷类型: {defect_desc}\n\n"
            f"原始代码:\n```\n{sliced.to_prompt_text()}\n```"
        )
        raw = self._backend.invoke(self._fix_system_prompt, user_msg)
        data = self._parser._parse_json(raw)
        changes = data.get("changes", [])
        resolved = self._resolve_changes(sliced, changes)
        suggestion_text = data.get("explanation", "") or "; ".join(
            c.get("explanation", "") for c in changes
        )
        return {"suggestion": suggestion_text, "changes": resolved}

    @staticmethod
    def _resolve_changes(sliced, changes: list) -> list:
        """将 LLM 输出的 original_code 匹配到切片代码中，解析行号。

        在每个 fragment 中搜索 original_code，找到后计算行号偏移。
        未匹配到的 change 保留 original_code 但 start_line/end_line 为 0。
        """
        resolved = []
        for c in changes:
            original = c.get("original_code", "")
            fixed = c.get("fixed_code", "")
            explanation = c.get("explanation", "")
            start, end = _search_code(sliced, original)
            resolved.append({
                "start_line": start,
                "end_line": end,
                "original_code": original,
                "fixed_code": fixed,
                "explanation": explanation,
            })
        return resolved

    @staticmethod
    def _set_position(result: AuditResult, sliced) -> None:
        """从 SlicedCode 提取位置和代码切片文本，写入 AuditResult。"""
        result.source_file, result.source_line_start, result.source_line_end = \
            sliced.primary_location()
        result.slice_code = sliced.to_prompt_text()

    def _cache_put(self, result: AuditResult) -> None:
        """写入缓存（如有）。"""
        if self._cache:
            self._cache.set(result)

    def _call_llm(self, sliced, weakness: str, system_prompt: str,
                   previous_result: AuditResult = None,
                   enable_fix: bool = False) -> AuditResult:
        user_msg = self._prompt_builder.build_audit_prompt(
            sliced.to_prompt_text(), weakness,
            previous_result=previous_result,
            include_fix_instruction=not enable_fix,
        )
        raw = self._backend.invoke(system_prompt, user_msg)
        return self._parser.parse(raw)


def _search_code(sliced, original: str) -> tuple:
    """在 SlicedCode 的 fragments 中搜索 original_code，返回 (start_line, end_line)。

    未找到时返回 (0, 0)。
    """
    target = original.strip("\n")
    if not target:
        return 0, 0
    target_lines = target.split("\n")

    for frag in sliced.fragments:
        frag_code = frag.code
        idx = frag_code.find(target)
        if idx == -1:
            continue
        line_offset = frag_code[:idx].count("\n")
        start_line = frag.start_line + line_offset
        end_line = start_line + len(target_lines) - 1
        return start_line, end_line

    return 0, 0
