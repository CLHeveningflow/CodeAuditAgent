"""CodeSlicerAgent — 阶段 3: 代码切片

对每个缺陷的 Trace 路径，自适应提取代码片段：
- 小函数（≤50行）→ 全量提取
- 大函数 → 上下文窗口（±15行）
- 支持规则驱动渐进扩展
"""

import json
import logging
import os

from .base import BaseAgent, PipelineState
from tools import TraceSlice
from tools.SlicedCode import SlicedCode, CodeFragment
from SourceSummarizer.treesitter import find_structure_by_line

logger = logging.getLogger(__name__)

SMALL_STRUCT_THRESHOLD = 50
CONTEXT_HALF = 15
MERGE_GAP = 10
GLOBAL_WINDOW = 10
MAX_EXPAND_ROUNDS = 3
MAX_TOTAL_LINES = 200


class CodeSlicerAgent(BaseAgent):

    def __init__(self, state: PipelineState):
        super().__init__(state)
        self._data: dict = {}
        self._format: str = "tree-sitter"
        self._file_cache: dict = {}  # abs_path → [lines]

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

    # ── 主入口 ──────────────────────────────────────────────

    def slice_bug(self, bug_info) -> SlicedCode:
        """对单个缺陷做自适应切片，返回结构化 SlicedCode。"""
        logger.debug("Slicing bug %s (%s): %d trace nodes",
                     bug_info.id, bug_info.weak, len(bug_info.info))
        trace_nodes = TraceSlice.getTraceFunFromBugInfo(
            bug_info=bug_info, source_dirc=self.state.source_dir
        )

        if self._format == "tree-sitter":
            sliced = self._adaptive_slice(bug_info.id, trace_nodes)
        else:
            sliced = self._doxygen_slice(bug_info.id, trace_nodes)

        for _ in range(MAX_EXPAND_ROUNDS):
            if not self._needs_expand(sliced):
                break
            sliced = self._apply_expand_rules(sliced)

        # Fragment breakdown for file log
        kinds = {}
        for f in sliced.fragments:
            kinds[f.fragment_kind] = kinds.get(f.fragment_kind, 0) + 1
        logger.debug(
            "Bug %s sliced: %d fragments (%s), %d total lines [trace_count=%d]",
            bug_info.id, len(sliced.fragments),
            ", ".join(f"{k}={v}" for k, v in sorted(kinds.items())),
            sliced.total_lines(), sliced.trace_count,
        )
        for f in sliced.fragments:
            logger.debug(
                "  [%s] %s %s(): L%d-%d (%d lines)%s",
                f.fragment_kind, f.file_path, f.structure_name or "(global)",
                f.start_line, f.end_line, f.line_count,
                f" trace_refs={f.trace_refs}" if f.trace_refs else "",
            )
        logger.info("Bug %s sliced: %d lines, %d fragments",
                    bug_info.id, sliced.total_lines(), len(sliced.fragments))

        return sliced

    # ── 自适应切片 (tree-sitter) ──────────────────────────────

    def _adaptive_slice(self, bug_id: str, trace_nodes: list) -> SlicedCode:
        """每个 trace node 对应一个 CodeFragment，提取后合并。"""
        fragments = []
        # 去重: 同一 (file, struct_name) 只提取一次，合并 trace_refs
        seen: dict[tuple, int] = {}  # (file, struct_name) → fragment_index

        for i, (abs_path, _fun, line, info) in enumerate(trace_nodes):
            rel_path = self._rel_path(abs_path)
            structure = find_structure_by_line(self._data, abs_path, line)

            if structure is None:
                key = (rel_path, "")
                if key in seen:
                    existing = fragments[seen[key]]
                    existing.trace_refs.append(i)
                    if line < existing.start_line or line > existing.end_line:
                        fragments[seen[key]] = self._widen_fragment(
                            existing, line, None,
                        )
                    continue
                seen[key] = len(fragments)
                frag = self._build_single_line(
                    abs_path, rel_path, line, i, info,
                )
            else:
                struct_name = structure.get("name", "")
                struct_size = structure["end_line"] - structure["start_line"] + 1
                key = (rel_path, struct_name)

                if key in seen:
                    # 同一个结构体，追加 trace_ref，不重复提取代码
                    existing = fragments[seen[key]]
                    existing.trace_refs.append(i)
                    # 如果新 trace line 在现有窗口外，扩张窗口
                    if line < existing.start_line or line > existing.end_line:
                        fragments[seen[key]] = self._widen_fragment(
                            existing, line, structure,
                        )
                    continue

                seen[key] = len(fragments)
                if struct_size <= SMALL_STRUCT_THRESHOLD:
                    frag = self._build_full_function(
                        abs_path, rel_path, structure, i, line, info,
                    )
                else:
                    frag = self._build_context_window(
                        abs_path, rel_path, structure, i, line, info,
                    )
            fragments.append(frag)

        # 合并间距 ≤ MERGE_GAP 的相邻窗口
        fragments = self._merge_adjacent(fragments)
        return SlicedCode(
            bug_id=bug_id,
            source_dir=self.state.source_dir,
            fragments=fragments,
            trace_count=len(trace_nodes),
        )

    def _build_full_function(
        self, abs_path: str, rel_path: str,
        structure: dict, trace_idx: int, line: int, info: str,
    ) -> CodeFragment:
        """提取完整结构体，标注 trace 行。"""
        lines = self._read_file(abs_path)
        start = structure["start_line"] - 1
        end = structure["end_line"]
        code_lines = list(lines[start:end]) if lines else []
        _annotate_trace(code_lines, line, structure["start_line"], trace_idx, info)

        return CodeFragment(
            file_path=rel_path,
            start_line=structure["start_line"],
            end_line=structure["end_line"],
            code="".join(code_lines),
            structure_name=structure.get("name", ""),
            structure_type=structure.get("type", ""),
            trace_refs=[trace_idx],
            fragment_kind="full_function",
            struct_start_line=structure["start_line"],
            struct_end_line=structure["end_line"],
            struct_signature=structure.get("signature", ""),
        )

    def _build_context_window(
        self, abs_path: str, rel_path: str,
        structure: dict, trace_idx: int, line: int, info: str,
    ) -> CodeFragment:
        """大函数：提取 trace line 周围 ±CONTEXT_HALF 行。"""
        ss, se = structure["start_line"], structure["end_line"]
        ws = max(ss, line - CONTEXT_HALF)
        we = min(se, line + CONTEXT_HALF)

        lines = self._read_file(abs_path)
        code_lines = list(lines[ws - 1 : we]) if lines else []
        _annotate_trace(code_lines, line, ws, trace_idx, info)

        return CodeFragment(
            file_path=rel_path,
            start_line=ws, end_line=we,
            code="".join(code_lines),
            structure_name=structure.get("name", ""),
            structure_type=structure.get("type", ""),
            trace_refs=[trace_idx],
            fragment_kind="context_window",
            struct_start_line=ss, struct_end_line=se,
            struct_signature=structure.get("signature", ""),
        )

    def _build_single_line(
        self, abs_path: str, rel_path: str,
        line: int, trace_idx: int, info: str,
    ) -> CodeFragment:
        """无结构体包裹时的单行/小窗口提取。"""
        ws = max(1, line - GLOBAL_WINDOW)
        we = line + GLOBAL_WINDOW

        lines = self._read_file(abs_path)
        code_lines = list(lines[ws - 1 : we]) if lines else []
        _annotate_trace(code_lines, line, ws, trace_idx, info)

        return CodeFragment(
            file_path=rel_path,
            start_line=ws, end_line=we,
            code="".join(code_lines),
            structure_name="",
            structure_type="global",
            trace_refs=[trace_idx],
            fragment_kind="context_window",
            struct_start_line=0, struct_end_line=0,
            struct_signature="",
        )

    def _widen_fragment(
        self, frag: CodeFragment, line: int, structure: dict,
    ) -> CodeFragment:
        """扩张已有 fragment 的窗口以包含新 trace line。"""
        new_start = min(frag.start_line, line - CONTEXT_HALF)
        new_end = max(frag.end_line, line + CONTEXT_HALF)
        if structure:
            new_start = max(structure["start_line"], new_start)
            new_end = min(structure["end_line"], new_end)

        abs_path = self._resolve_path(frag.file_path)
        lines = self._read_file(abs_path)
        code_lines = list(lines[new_start - 1 : new_end]) if lines else []

        return CodeFragment(
            file_path=frag.file_path,
            start_line=new_start, end_line=new_end,
            code="".join(code_lines),
            structure_name=frag.structure_name,
            structure_type=frag.structure_type,
            trace_refs=frag.trace_refs,
            fragment_kind=frag.fragment_kind,
            struct_start_line=frag.struct_start_line,
            struct_end_line=frag.struct_end_line,
            struct_signature=frag.struct_signature,
        )

    def _merge_adjacent(self, fragments: list) -> list:
        """合并同一结构体内间距 ≤ MERGE_GAP 的 fragment。"""
        if len(fragments) <= 1:
            return fragments

        sorted_frags = sorted(fragments, key=lambda f: (f.file_path, f.start_line))
        merged = []
        cur = sorted_frags[0]

        for nxt in sorted_frags[1:]:
            same = (
                cur.file_path == nxt.file_path
                and cur.structure_name == nxt.structure_name
                and cur.structure_name != ""
            )
            gap = nxt.start_line - cur.end_line
            if same and gap <= MERGE_GAP:
                cur = self._merge_pair(cur, nxt)
            else:
                merged.append(cur)
                cur = nxt

        merged.append(cur)
        return merged

    def _merge_pair(self, a: CodeFragment, b: CodeFragment) -> CodeFragment:
        """合并两个 CodeFragment 为一个。"""
        abs_path = self._resolve_path(a.file_path)
        lines = self._read_file(abs_path)
        new_start = min(a.start_line, b.start_line)
        new_end = max(a.end_line, b.end_line)
        code_lines = list(lines[new_start - 1 : new_end]) if lines else []

        return CodeFragment(
            file_path=a.file_path,
            start_line=new_start, end_line=new_end,
            code="".join(code_lines),
            structure_name=a.structure_name,
            structure_type=a.structure_type,
            trace_refs=sorted(set(a.trace_refs + b.trace_refs)),
            fragment_kind=a.fragment_kind,
            struct_start_line=a.struct_start_line,
            struct_end_line=a.struct_end_line,
            struct_signature=a.struct_signature,
        )

    # ── Doxygen 兼容 ──────────────────────────────────────────

    def _doxygen_slice(self, bug_id: str, trace_nodes: list) -> SlicedCode:
        """Doxygen 格式：保持现有全量函数提取（返回新结构包装）。"""
        code_str = TraceSlice.get_slice_code(self._data, trace_nodes)
        # doxygen 不支持 fragment 级扩展，标记为 full_function
        return SlicedCode(
            bug_id=bug_id,
            source_dir=self.state.source_dir,
            fragments=[CodeFragment(
                file_path="", start_line=0, end_line=0,
                code=code_str, fragment_kind="full_function",
            )],
            trace_count=len(trace_nodes),
        )

    # ── 规则驱动扩展 ──────────────────────────────────────────

    def _needs_expand(self, sliced: SlicedCode) -> bool:
        if sliced.total_lines() >= MAX_TOTAL_LINES:
            return False
        if not sliced.fragments:
            return False
        for frag in sliced.fragments:
            if frag.fragment_kind == "context_window":
                if frag.line_count < 5:
                    return True
                if frag.line_count < 10 and frag.struct_start_line > 0:
                    return True
        return False

    def _apply_expand_rules(self, sliced: SlicedCode) -> SlicedCode:
        """逐 fragment 检查，首轮命中的立即返回。"""
        for frag in sliced.fragments:
            for trace_idx in frag.trace_refs:
                if frag.fragment_kind == "context_window":
                    if frag.line_count < 5 and frag.struct_start_line > 0:
                        return sliced.expand_to_full_function(
                            trace_idx, file_lines_cache=self._file_cache,
                        )
                    if frag.line_count < 10:
                        return sliced.expand_window(
                            trace_idx, file_lines_cache=self._file_cache,
                            before=CONTEXT_HALF, after=CONTEXT_HALF,
                        )
        return sliced

    # ── 工具方法 ──────────────────────────────────────────────

    def _resolve_path(self, rel_path: str) -> str:
        if os.path.isabs(rel_path):
            return rel_path
        return os.path.join(self.state.source_dir, rel_path)

    def _rel_path(self, abs_path: str) -> str:
        """绝对路径 → 相对路径（用于 SARIF 输出）。"""
        src = os.path.abspath(self.state.source_dir)
        if abs_path.startswith(src):
            return os.path.relpath(abs_path, src).replace("\\", "/")
        return abs_path

    def _read_file(self, abs_path: str) -> list | None:
        if abs_path in self._file_cache:
            return self._file_cache[abs_path]
        try:
            with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            self._file_cache[abs_path] = lines
            return lines
        except (FileNotFoundError, OSError) as e:
            logger.warning(f"Cannot read file {abs_path}: {e}")
            return None


# ── 辅助函数 ──────────────────────────────────────────────────

def _annotate_trace(
    code_lines: list, trace_line: int, base_line: int,
    trace_idx: int, info: str,
) -> None:
    """在 trace 所在行末尾添加 // trace N: info 标注。"""
    idx = trace_line - base_line
    if 0 <= idx < len(code_lines):
        line_str = code_lines[idx].rstrip("\n").rstrip("\r")
        annotation = f" // trace {trace_idx}: {info}"
        code_lines[idx] = line_str + annotation + "\n"
