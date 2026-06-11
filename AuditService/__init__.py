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

        # ── System prompt ──
        prompt_path = config.prompt_dir / "analysis_all.txt"
        if prompt_path.exists():
            self._system_prompt = prompt_path.read_text(encoding="utf-8")
        else:
            self._system_prompt = ""
            logger.warning("System prompt file not found: %s", prompt_path)

        self._skip = _get_skip_list(config.weakness_des, config.skip_weakness)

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
        if not self._system_prompt:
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
        result = self._call_llm(sliced, defect_desc)
        result.bug_id = bug_info.id
        result.weakness = bug_info.weak
        result.rounds_used = 1
        self._set_position(result, sliced)

        if result.confidence_pct >= CONFIDENCE_THRESHOLD:
            self._cache_put(result)
            return result

        # Round 2: 上下文扩展
        if sliced.total_lines() >= MAX_TOTAL_LINES:
            logger.info(
                "Bug %s: confidence=%d but already at %d lines, accepting result",
                bug_info.id, result.confidence_pct, sliced.total_lines(),
            )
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
            self._cache_put(result)
            return result

        result2 = self._call_llm(expanded, defect_desc, previous_result=result)
        result2.bug_id = bug_info.id
        result2.weakness = bug_info.weak
        result2.rounds_used = 2
        result2.expanded = True
        self._set_position(result2, expanded)
        self._cache_put(result2)
        return result2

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
        defect_desc = self._prompt_builder.get_defect_description(bug_info.weak)
        user_msg = self._prompt_builder.build_audit_prompt(
            sliced.to_prompt_text(), defect_desc,
        )
        return f"--- Bug ID: {bug_info.id} ---\n{self._system_prompt}\n\n{user_msg}"

    # ── 内部方法 ──────────────────────────────────────────────────────

    @staticmethod
    def _set_position(result: AuditResult, sliced) -> None:
        """从 SlicedCode 提取主位置并写入 AuditResult。"""
        result.source_file, result.source_line_start, result.source_line_end = \
            sliced.primary_location()

    def _cache_put(self, result: AuditResult) -> None:
        """写入缓存（如有）。"""
        if self._cache:
            self._cache.set(result)

    def _call_llm(self, sliced, defect_desc: str, previous_result: AuditResult = None) -> AuditResult:
        user_msg = self._prompt_builder.build_audit_prompt(
            sliced.to_prompt_text(), defect_desc,
            previous_result=previous_result,
        )
        raw = self._backend.invoke(self._system_prompt, user_msg)
        return self._parser.parse(raw)
