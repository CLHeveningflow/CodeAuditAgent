import json
import logging
import os
import sys
from pathlib import Path

from .base import PipelineState
from .source_parser import SourceParserAgent
from .report_parser import ReportParserAgent
from .code_slicer import CodeSlicerAgent
from .report_generator import ResultWriter
from AuditService import AuditConfig, AuditService

logger = logging.getLogger(__name__)


class AnalysisOrchestrator:
    """5 阶段流水线编排器。

    串联 SourceParser → ReportParser → CodeSlicer → LLMAudit → ReportGenerator。
    支持两种运行模式：assistant（含 LLM 调用）和 prompt-only（仅生成 Prompt）。
    """

    def __init__(self, state: PipelineState):
        self.state = state

    # ── 共享：Stage 1-3 ──────────────────────────────────────────────

    def _run_stages_1_to_3(self) -> CodeSlicerAgent:
        """Stage 1-3: 源码摘要 → 报告解析 → 代码切片，返回 slicer。"""
        s = self.state

        if s.summary_path:
            logger.info("=== Stage 1: SKIPPED (using pre-computed summary: %s) ===", s.summary_path)
            s.parser_output_path = s.summary_path
        else:
            logger.info("=== Stage 1: Source Summarization ===")
            s.current_stage = 1
            s = SourceParserAgent(s).run()

        if s.sarif_path:
            logger.info("=== Stage 2: SKIPPED (using pre-computed SARIF: %s) ===", s.sarif_path)
            s.current_stage = 2
            s = self._load_sarif(s)
        else:
            logger.info("=== Stage 2: Report Parsing ===")
            s.current_stage = 2
            s = ReportParserAgent(s).run()

        logger.info("=== Stage 3: Code Slicing ===")
        s.current_stage = 3
        slicer = CodeSlicerAgent(s)
        slicer.run()
        return slicer

    def run(self) -> PipelineState:
        """执行完整 5 阶段流水线。

        依次运行：源码摘要 → 报告解析 → 代码切片 → LLM 审计 → 报告生成。

        Returns:
            更新后的 PipelineState，含 processed_count、result_count、errors。
        """

        s = self.state

        # ---- Stages 1-3: Source Summarization → Report Parsing → Code Slicing ----
        self._run_stages_1_to_3()

        # ---- Stage 4: LLM Audit (delegated to AuditService) ----
        logger.info("=== Stage 4: LLM Audit ===")
        s.current_stage = 4

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        config = AuditConfig(
            source_dir=Path(s.source_dir),
            summary_path=Path(s.summary_path or s.parser_output_path),
            prompt_dir=Path(base_dir) / s.prompt_dir,
            model_config=s.llm_model_config,
            weakness_des=s.weakness_des,
            skip_weakness=s.skip_weakness,
            enable_fix=s.enable_fix,
        )
        service = AuditService(config)

        bug_infos = s.filter_by_bugid(s.bug_infos)
        if s.bugid and not bug_infos:
            return s

        writer = ResultWriter(Path(s.output_path))
        logger.info(f"Processing {len(bug_infos)} bugs")

        for i, bug_info in enumerate(bug_infos):
            if s.limit and s.processed_count >= s.limit:
                logger.info(f"Limit of {s.limit} bugs reached. Stopping.")
                break

            s.processed_count += 1
            logger.info(
                f"[{s.processed_count}/{len(bug_infos)}] "
                f"Bug {bug_info.id} ({bug_info.weak})"
            )

            if service.should_skip(bug_info.weak):
                try:
                    result = service.audit_skip(bug_info)
                    writer.add(result)
                except Exception as e:
                    logger.error(f"Error slicing skip-rule {bug_info.id}: {e}")
                    writer.add_error(bug_info.id, str(e))
                continue

            try:
                result = service.audit(bug_info)
                writer.add(result)
            except Exception as e:
                logger.error(f"Error processing bug {bug_info.id}: {e}")
                writer.add_error(bug_info.id, str(e))
                continue

        # ---- Stage 5: Report Generation ----
        logger.info("=== Stage 5: Report Generation ===")
        s.current_stage = 5
        stats = writer.save()
        s.result_count = len(writer.results)

        logger.info(
            "Pipeline complete. %d processed, %d results, %d skipped, %d errors.",
            s.processed_count, s.result_count, stats["skipped"], stats["errors"],
        )
        return s

    def run_prompt_only(self) -> PipelineState:
        """Prompt-only mode: generate prompts without calling LLM."""
        s = self.state
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        # ---- Stages 1-3 ----
        self._run_stages_1_to_3()

        logger.info("=== Prompt-only: Generating prompts ===")
        s.current_stage = 4

        config = AuditConfig(
            source_dir=Path(s.source_dir),
            summary_path=Path(s.summary_path or s.parser_output_path),
            prompt_dir=Path(base_dir) / s.prompt_dir,
            model_config={},
            weakness_des=s.weakness_des,
            skip_weakness=s.skip_weakness,
            enable_fix=s.enable_fix,
        )
        service = AuditService(config)

        bug_infos = s.filter_by_bugid(s.bug_infos)
        if s.bugid and not bug_infos:
            return s

        out_stream = sys.stdout
        if s.output_path and s.output_path != "analysis_result.json":
            try:
                out_stream = open(s.output_path, "w", encoding="utf-8")
            except Exception as e:
                logger.error(f"Failed to open output file {s.output_path}: {e}")
                return s

        for i, bug_info in enumerate(bug_infos):
            if s.limit and s.processed_count >= s.limit:
                break

            s.processed_count += 1
            logger.info(
                f"[{s.processed_count}/{len(bug_infos)}] "
                f"Bug {bug_info.id} ({bug_info.weak})"
            )

            if service.should_skip(bug_info.weak):
                continue

            try:
                prompt = service.generate_prompt(bug_info)
                print(prompt, file=out_stream)
                print("=" * 80 + "\n", file=out_stream)
            except Exception as e:
                logger.error(f"Error generating prompt for bug {bug_info.id}: {e}")

        if out_stream != sys.stdout:
            out_stream.close()
            logger.info(f"Prompts saved to {s.output_path}")

        return s

    @staticmethod
    def _load_sarif(s: PipelineState) -> PipelineState:
        """Load a pre-computed SARIF JSON file and convert to Bug_Info list."""
        from tools.sarif_to_buginfo import convert as sarif_to_buginfo

        with open(s.sarif_path, "r", encoding="utf-8") as f:
            sarif = json.load(f)

        s.bug_infos = s.filter_by_bugid(sarif_to_buginfo(sarif))
        s.bug_count = len(s.bug_infos)
        logger.info("Loaded %d bugs from SARIF", s.bug_count)
        return s
