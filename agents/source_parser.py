import os
import logging

from .base import BaseAgent, PipelineState
from tools.TreeSitterSummarizer import TreeSitterSummarizer, detect_language
from tools.DoxygenParser import DoxygenParser

logger = logging.getLogger(__name__)


class SourceParserAgent(BaseAgent):

    def run(self) -> PipelineState:
        s = self.state

        # Auto-detect language when not explicitly set or using tree-sitter
        if s.parser_backend == "tree-sitter":
            detected = detect_language(s.source_dir)
            if s.language is not None:
                logger.info(f"Using explicit language: {s.language}")
            else:
                s.language = detected
                logger.info(f"Auto-detected language: {s.language}")
        else:
            s.language = "c"

        # Cache check
        if not s.force_parse and os.path.exists(s.parser_output_path):
            logger.info(f"Using cached summary: {s.parser_output_path}")
            return s

        if s.parser_backend == "tree-sitter":
            logger.info(f"Running TreeSitterSummarizer (language={s.language})...")
            summarizer = TreeSitterSummarizer(language=s.language)
            summarizer.process(s.source_dir, s.parser_output_path)
        elif s.parser_backend == "doxygen":
            if not s.doxyparse_path:
                raise ValueError("Doxygen parser requires --doxyparse path")
            logger.info("Running DoxygenParser...")
            parser = DoxygenParser(s.doxyparse_path, s.doxyparse_nopre_path)
            parser.process(s.source_dir, s.parser_output_path)

        return s
