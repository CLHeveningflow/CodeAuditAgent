import os
import sys
import logging

from .base import PipelineState
from .source_parser import SourceParserAgent
from .report_parser import ReportParserAgent
from .code_slicer import CodeSlicerAgent
from .llm_audit import PromptBuilderAgent
from .report_generator import ReportGenerator
from llmtools.Agent import BasicAssistant

logger = logging.getLogger(__name__)


class AnalysisOrchestrator:

    def __init__(self, state: PipelineState):
        self.state = state

    def run(self) -> PipelineState:
        s = self.state

        # ---- Stage 1: Source Summarization ----
        logger.info("=== Stage 1: Source Summarization ===")
        s.current_stage = 1
        s = SourceParserAgent(s).run()

        # ---- Stage 2: Report Parsing ----
        logger.info("=== Stage 2: Report Parsing ===")
        s.current_stage = 2
        s = ReportParserAgent(s).run()

        # ---- Stage 3: Code Slicing Setup ----
        logger.info("=== Stage 3: Code Slicing ===")
        s.current_stage = 3
        slicer = CodeSlicerAgent(s)
        s = slicer.run()

        # ---- Stage 4: LLM Audit (per-bug loop) ----
        logger.info("=== Stage 4: LLM Audit ===")
        s.current_stage = 4
        prompt_builder = PromptBuilderAgent(s)

        assistant = BasicAssistant(
            llm_openai_model=s.llm_model_config,
            prompts_path=s.prompts_path,
            bug_report=s.bug_report_path,
            weakness_des=s.weakness_des,
            skip_weakness=s.skip_weakness or BasicAssistant.SKIP_WEAKNESS,
        )

        if s.bugid:
            bug_infos = [b for b in s.bug_infos if b.id == s.bugid]
            if not bug_infos:
                logger.warning(f"No bug found with ID: {s.bugid}")
                return s
        else:
            bug_infos = s.bug_infos

        report_gen = ReportGenerator(s)
        logger.info(f"Processing {len(bug_infos)} bugs")

        for i, bug_info in enumerate(bug_infos):
            if prompt_builder.should_skip(bug_info.weak):
                continue
            if s.limit and s.processed_count >= s.limit:
                logger.info(f"Limit of {s.limit} bugs reached. Stopping.")
                break

            s.processed_count += 1
            logger.info(
                f"[{s.processed_count}/{len(bug_infos)}] "
                f"Bug {bug_info.id} ({bug_info.weak})"
            )

            try:
                sliced = slicer.slice_bug(bug_info)
                code = sliced.to_prompt_text()
                defect_desc = prompt_builder.get_defect_description(bug_info.weak)

                total_lines = sliced.total_lines()
                if total_lines > 100:
                    logger.warning(
                        f"Code snippet is long ({total_lines} lines)"
                    )

                result_text = assistant.analysis(defect_desc, code)
                report_gen.add_result(
                    bug_id=bug_info.id,
                    weakness=bug_info.weak,
                    description=defect_desc,
                    code_snippet=code,
                    analysis_result=result_text,
                )
            except Exception as e:
                logger.error(f"Error processing bug {bug_info.id}: {e}")
                s.errors.append({"bug_id": bug_info.id, "error": str(e)})
                continue

        # ---- Stage 5: Report Generation ----
        logger.info("=== Stage 5: Report Generation ===")
        s.current_stage = 5
        report_gen.save()

        logger.info(f"Pipeline complete. Processed {s.processed_count} bugs, "
                    f"{s.result_count} results, {len(s.errors)} errors.")
        return s

    def run_prompt_only(self) -> PipelineState:
        """Prompt-only mode: generate prompts without calling LLM."""
        s = self.state
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        logger.info("=== Stage 1: Source Summarization ===")
        s.current_stage = 1
        s = SourceParserAgent(s).run()

        logger.info("=== Stage 2: Report Parsing ===")
        s.current_stage = 2
        s = ReportParserAgent(s).run()

        logger.info("=== Stage 3: Code Slicing ===")
        s.current_stage = 3
        slicer = CodeSlicerAgent(s)
        s = slicer.run()

        logger.info("=== Prompt-only: Generating prompts ===")
        s.current_stage = 4
        prompt_builder = PromptBuilderAgent(s)

        if s.bugid:
            bug_infos = [b for b in s.bug_infos if b.id == s.bugid]
            if not bug_infos:
                logger.warning(f"No bug found with ID: {s.bugid}")
                return s
        else:
            bug_infos = s.bug_infos

        # Load base prompt
        base_prompt = prompt_builder.load_base_prompt(s.prompt_dir, base_dir)

        out_stream = sys.stdout
        if s.output_path and s.output_path != "analysis_result.json":
            try:
                out_stream = open(s.output_path, "w", encoding="utf-8")
            except Exception as e:
                logger.error(f"Failed to open output file {s.output_path}: {e}")
                return s

        for i, bug_info in enumerate(bug_infos):
            if prompt_builder.should_skip(bug_info.weak):
                continue
            if s.limit and s.processed_count >= s.limit:
                break

            s.processed_count += 1
            logger.info(
                f"[{s.processed_count}/{len(bug_infos)}] "
                f"Bug {bug_info.id} ({bug_info.weak})"
            )

            try:
                sliced = slicer.slice_bug(bug_info)
                code = sliced.to_prompt_text()
                defect_desc = prompt_builder.get_defect_description(bug_info.weak)
                analysis_request = prompt_builder.build_analysis_request(
                    defect_desc, code
                )
                full_prompt = (
                    f"{base_prompt}\n\n--- Bug ID: {bug_info.id} ---\n"
                    f"{analysis_request}\n"
                )
                print(full_prompt, file=out_stream)
                print("=" * 80 + "\n", file=out_stream)
            except Exception as e:
                logger.error(f"Error generating prompt for bug {bug_info.id}: {e}")

        if out_stream != sys.stdout:
            out_stream.close()
            logger.info(f"Prompts saved to {s.output_path}")

        return s
