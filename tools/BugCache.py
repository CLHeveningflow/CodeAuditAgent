"""BugCache — 审计结果本地缓存，支持中断恢复。

以 bug_id 为 key，JSON 文件持久化。预留 DB 接口。
"""

import json
import logging
from pathlib import Path

from .AuditResult import AuditResult

logger = logging.getLogger(__name__)


class BugCache:
    """审计结果缓存。

    每次 set() 即时写盘，确保中断后已分析结果不丢失。
    加载时自动从磁盘恢复。

    Usage:
        cache = BugCache(Path("analysis_cache.json"))
        result = cache.get(bug_id)  # None if miss
        cache.set(result)           # writes through immediately
    """

    def __init__(self, path: Path):
        self._path = path
        self._data: dict[str, dict] = {}
        self._hits = 0
        self._load()

    # ── 公开 API ──────────────────────────────────────────────────────

    def get(self, bug_id: str) -> AuditResult | None:
        """查询缓存。命中返回 AuditResult，未命中返回 None。"""
        entry = self._data.get(bug_id)
        if entry is None:
            return None
        self._hits += 1
        fs = entry.get("fix_suggestion")
        if isinstance(fs, str):
            fs = {"suggestion": fs, "changes": []}
        return AuditResult(
            bug_id=entry["id"],
            weakness=entry["weakness"],
            verdict=entry["verdict"],
            confidence=entry["confidence"],
            steps=entry.get("steps", []),
            fix_suggestion=fs,
            missing_info=entry.get("missing_info", ""),
            rounds_used=entry.get("rounds_used", 1),
            expanded=entry.get("expanded", False),
            raw_response="(cached)",
            source_file=entry.get("source_file", ""),
            source_line_start=entry.get("source_line_start", 0),
            source_line_end=entry.get("source_line_end", 0),
        )

    def set(self, result: AuditResult) -> None:
        """写入缓存（即时落盘）。"""
        self._data[result.bug_id] = result.to_dict()
        self._save()

    @property
    def hit_count(self) -> int:
        return self._hits

    # ── 内部 ──────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            self._data = json.loads(self._path.read_text(encoding="utf-8"))
            logger.info("Cache loaded: %d entries from %s", len(self._data), self._path)
        except Exception as e:
            logger.warning("Failed to load cache %s: %s, starting fresh", self._path, e)
            self._data = {}

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            logger.warning("Failed to save cache: %s", e)
