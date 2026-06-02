import json
import logging

from .base import PipelineState
from tools.AuditResult import AuditResult

logger = logging.getLogger(__name__)


class ReportGenerator:
    """Stage 5: 审计结果收集与持久化。

    通过 add_result() 逐条收集 AuditResult，最后 save() 写入 JSON。
    """

    def __init__(self, state: PipelineState):
        self.state = state
        self.results: list[dict] = []

    def add_result(self, result: AuditResult):
        """从 AuditResult 提取字段写入结果列表。"""
        self.results.append(result.to_dict())
        self.state.result_count = len(self.results)

    def save(self):
        """将收集的结果写入 state.output_path 指定的 JSON 文件。"""
        path = self.state.output_path
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.results, f, indent=2, ensure_ascii=False)
        logger.info(f"Results saved to {path} ({self.state.result_count} entries)")
