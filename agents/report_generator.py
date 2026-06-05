"""Stage 5: 审计结果收集与持久化。

支持 JSON + CSV 双输出，可选中途 check-pointing 防崩溃丢失。
"""

import csv
import json
import logging
from pathlib import Path

from tools.AuditResult import AuditResult

logger = logging.getLogger(__name__)


class ResultWriter:
    """审计结果收集器。

    Usage:
        writer = ResultWriter(Path("results.json"), checkpoint_interval=10)
        writer.add(result)
        stats = writer.save()  # → dict
    """

    def __init__(self, output_path: Path, checkpoint_interval: int = 0):
        self._output_path = output_path
        self._checkpoint_interval = checkpoint_interval
        self.results: list[dict] = []
        self.errors: list[dict] = []
        self.skipped: int = 0

    # ── 收集 ────────────────────────────────────────────────────────

    def add(self, result: AuditResult) -> None:
        """追加一条审计结果。若达到 checkpoint 间隔则自动写中间文件。"""
        self.results.append(result.to_dict())
        if self._checkpoint_interval and len(self.results) % self._checkpoint_interval == 0:
            self._write_checkpoint()

    def add_error(self, bug_id: str, error: str) -> None:
        """记录处理失败的 bug。"""
        self.errors.append({"bug_id": bug_id, "error": error})

    def add_skip(self) -> None:
        """计数一条跳过的缺陷。"""
        self.skipped += 1

    # ── 持久化 ──────────────────────────────────────────────────────

    def save(self) -> dict:
        """写入最终文件（JSON + CSV），返回汇总统计。"""
        stats = self._build_stats()

        self._write_json(stats)
        self._write_csv()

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
            "fix_suggestion", "rounds_used", "expanded",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.results)
        logger.info("CSV saved to %s", csv_path)

    def _write_checkpoint(self) -> None:
        n = len(self.results)
        checkpoint_path = self._output_path.with_stem(
            f"{self._output_path.stem}_checkpoint_{n}"
        )
        checkpoint_path.write_text(
            json.dumps(self.results, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        logger.info("Checkpoint saved to %s", checkpoint_path)


# ── 保留旧名兼容 ──────────────────────────────────────────────────

ReportGenerator = ResultWriter
