import json
import logging

from .base import BaseAgent, PipelineState
from tools import TraceSlice

logger = logging.getLogger(__name__)


class CodeSlicerAgent(BaseAgent):

    def __init__(self, state: PipelineState):
        super().__init__(state)
        self._data: dict = {}
        self._format: str = "tree-sitter"

    def run(self) -> PipelineState:
        s = self.state
        with open(s.parser_output_path, "r", encoding="utf-8") as f:
            self._data = json.load(f)

        self._format = self._detect_format()
        s.summary_format = self._format
        logger.info(f"Loaded summary, detected format: {self._format}")
        return s

    def _detect_format(self) -> str:
        for content in self._data.values():
            if isinstance(content, list):
                return "tree-sitter"
            if isinstance(content, dict):
                return "doxygen"
        return "tree-sitter"

    def slice_bug(self, bug_info) -> str:
        trace_nodes = TraceSlice.getTraceFunFromBugInfo(
            bug_info=bug_info, source_dirc=self.state.source_dir
        )
        if self._format == "tree-sitter":
            return TraceSlice.get_slice_code_v2(self._data, trace_nodes)
        else:
            return TraceSlice.get_slice_code(self._data, trace_nodes)
