import json
import logging

from .base import PipelineState

logger = logging.getLogger(__name__)


class ReportGenerator:

    def __init__(self, state: PipelineState):
        self.state = state
        self.results: list[dict] = []

    def add_result(self, bug_id: str, weakness: str, description: str,
                   code_snippet: str, analysis_result: str):
        self.results.append({
            "id": bug_id,
            "weakness": weakness,
            "description": description,
            "code_snippet": code_snippet,
            "analysis_result": analysis_result,
        })
        self.state.result_count = len(self.results)

    def save(self):
        path = self.state.output_path
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.results, f, indent=4, ensure_ascii=False)
        logger.info(f"Results saved to {path} ({self.state.result_count} entries)")
