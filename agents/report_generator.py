"""Stage 5: 审计结果收集与持久化。

支持 JSON + CSV 双输出，每分析完一条缺陷立即写入 JSON 防崩溃丢失。
"""

import csv
import json
import logging
from pathlib import Path

from tools.AuditResult import AuditResult

logger = logging.getLogger(__name__)


class ResultWriter:
    """审计结果收集器，每添加一条结果立即持久化到 JSON。

    Usage:
        writer = ResultWriter(Path("results.json"))
        writer.add(result)
        stats = writer.save()  # → dict (final JSON + CSV)
    """

    def __init__(self, output_path: Path):
        self._output_path = output_path
        self.results: list[dict] = []
        self.errors: list[dict] = []
        self.skipped: int = 0

    # ── 收集 ────────────────────────────────────────────────────────

    def add(self, result: AuditResult) -> None:
        """追加一条审计结果，立即写 JSON 到磁盘。"""
        self.results.append(result.to_dict())
        self._flush_json()

    def add_error(self, bug_id: str, error: str) -> None:
        """记录处理失败的 bug，立即写 JSON 到磁盘。"""
        self.errors.append({"bug_id": bug_id, "error": error})
        self._flush_json()

    def add_skip(self) -> None:
        """计数一条跳过的缺陷，立即写 JSON 到磁盘。"""
        self.skipped += 1
        self._flush_json()

    # ── 持久化 ────────────────────────────────────────────────────────

    def _flush_json(self) -> None:
        """将当前结果集合写入 JSON 文件（逐步持久化）。"""
        self._write_json(self._build_stats())

    def save(self) -> dict:
        """写入最终文件（JSON + CSV），返回汇总统计。"""
        stats = self._build_stats()

        self._write_json(stats)
        # self._write_csv()

        logger.info(
            "Results saved to %s (%d entries, %d TP, %d FP, %d skipped, %d errors)",
            self._output_path, stats["total_processed"],
            stats["true_positives"], stats["false_positives"],
            stats["skipped"], stats["errors"],
        )
        return stats

    # ── 内部方法 ────────────────────────────────────────────────────

    def _build_stats(self) -> dict:
        tp = sum(1 for r in self.results if r.get("verdict") == "true_positive")
        fp = sum(1 for r in self.results if r.get("verdict") == "false_positive")
        confidences = [r.get("confidence_pct", 0) for r in self.results]
        round2 = sum(1 for r in self.results if r.get("rounds_used", 1) >= 2)

        return {
            "total_processed": len(self.results) + self.skipped + len(self.errors),
            "true_positives": tp,
            "false_positives": fp,
            "skipped": self.skipped,
            "errors": len(self.errors),
            "avg_confidence_pct": round(sum(confidences) / len(confidences)) if confidences else 0,
            "round2_triggered": round2,
        }

    def _write_json(self, stats: dict) -> None:
        output = {
            "results": self.results,
            "errors": self.errors,
            "_summary": stats,
        }
        self._output_path.write_text(
            json.dumps(output, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def _write_csv(self) -> None:
        csv_path = self._output_path.with_suffix(".csv")
        fields = [
            "id", "weakness", "verdict", "confidence_pct",
            "fix_suggestion_text", "fix_code",
            "rounds_used", "expanded",
            "source_file", "source_line_start", "source_line_end",
            "slice_code",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.results)
        logger.info("CSV saved to %s", csv_path)
