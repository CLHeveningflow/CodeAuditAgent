"""SourceParserAgent — 阶段 1: 源码摘要

薄编排层：调 SourceSummarizer → function_summary.json → PipelineState
"""

import os
import logging

from .base import BaseAgent, PipelineState
from SourceSummarizer import SourceSummarizer, detect_language

logger = logging.getLogger(__name__)


class SourceParserAgent(BaseAgent):

    def run(self) -> PipelineState:
        s = self.state

        # Auto-detect language when not explicitly set or using tree-sitter
        if s.parser_backend == "tree-sitter":
            if s.language is not None:
                logger.info(f"Using explicit language: {s.language}")
            else:
                s.language = detect_language(s.source_dir)
                logger.info(f"Auto-detected language: {s.language}")
        else:
            s.language = "c"

        summarizer = SourceSummarizer(
            backend=s.parser_backend,
            language=s.language,
            doxyparse_path=s.doxyparse_path,
            doxyparse_nopre_path=s.doxyparse_nopre_path,
        )
        s.language = summarizer.summarize(
            s.source_dir, s.parser_output_path, force=s.force_parse
        )
        return s
