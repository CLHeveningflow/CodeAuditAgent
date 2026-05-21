"""ReportParserAgent — 阶段 2: 缺陷报告解析

薄编排层：调 FormatConverter → SARIF → Bug_Info → PipelineState
"""

import logging

from .base import BaseAgent, PipelineState

logger = logging.getLogger(__name__)


class ReportParserAgent(BaseAgent):

    def run(self) -> PipelineState:
        s = self.state

        from FormatConverter.converter import FormatConverter
        from tools.sarif_to_buginfo import convert as sarif_to_buginfo

        fc = FormatConverter(llm_client=None)
        try:
            sarif = fc.convert(s.bug_report_path, s.source_dir)
        except Exception as e:
            logger.error(f"FormatConverter failed: {e}")
            s.bug_infos = []
            s.bug_count = 0
            return s

        s.bug_infos = sarif_to_buginfo(sarif)

        if s.bugid:
            s.bug_infos = [b for b in s.bug_infos if b.id == s.bugid]
            if not s.bug_infos:
                logger.warning(f"No bug found with ID: {s.bugid}")

        s.bug_count = len(s.bug_infos)
        logger.info(f"Parsed {s.bug_count} bugs from report")
        return s
