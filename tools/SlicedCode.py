"""结构化代码切片数据模型

CodeFragment: 单个代码片段（原子单位）
SlicedCode: 一个缺陷的完整切片，支持渐进式扩展和文本渲染

扩展操作返回新 SlicedCode 实例，避免副作用。
"""

from dataclasses import dataclass, field, replace


@dataclass
class CodeFragment:
    """单个代码片段 — 切片的原子单位。

    trace_refs 记录哪些 trace node 索引命中此片段，
    扩展时通过 trace_idx 定位到对应 fragment。

    即使提取的是 context_window，也保留完整结构体边界
    (struct_start_line / struct_end_line)，以便扩展时还原。
    """
    file_path: str
    start_line: int          # 实际提取的起始行
    end_line: int            # 实际提取的结束行
    code: str                # 源码文本（已带 trace 标注）
    structure_name: str = ""
    structure_type: str = ""          # "function" | "macro" | "global"
    trace_refs: list = field(default_factory=list)
    fragment_kind: str = "full_function"  # "full_function" | "context_window" | "single_line"
    struct_start_line: int = 0       # 所属结构体的完整起始行（用于扩展）
    struct_end_line: int = 0         # 所属结构体的完整结束行
    struct_signature: str = ""       # 函数签名行（context_window 时作为前缀）

    @property
    def line_count(self) -> int:
        return max(1, self.code.count("\n") + (1 if self.code else 0))


@dataclass
class SlicedCode:
    """一个缺陷的完整切片，支持渐进式扩展。"""
    bug_id: str
    source_dir: str = ""
    fragments: list = field(default_factory=list)
    trace_count: int = 0

    # ── 文本渲染 ──────────────────────────────────────────────

    def to_prompt_text(self) -> str:
        """将 fragments 渲染为 LLM prompt 可用的文本。

        按 (file_path, start_line) 排序，同文件内合并相邻片段。
        """
        if not self.fragments:
            return ""

        ordered = sorted(self.fragments, key=lambda f: (f.file_path, f.start_line))

        parts = []
        current_file = None
        for frag in ordered:
            if frag.file_path != current_file:
                if current_file is not None:
                    parts.append("")
                parts.append(f"// ===== {frag.file_path} =====")
                current_file = frag.file_path

            # 如果有签名且窗口不包含签名行，先输出签名
            if (
                frag.struct_signature
                and frag.fragment_kind == "context_window"
                and frag.struct_start_line > 0
                and frag.start_line > frag.struct_start_line
            ):
                parts.append(frag.struct_signature)

            parts.append(frag.code.rstrip("\n"))

        return "\n".join(parts)

    def total_lines(self) -> int:
        """所有 fragment 的总行数，用于限制检查。"""
        return sum(f.line_count for f in self.fragments)

    def primary_location(self) -> tuple:
        """返回切片的主位置 (file_path, start_line, end_line)。

        优先取第一个带 trace 标注的 fragment，fallback 到第一个 fragment。
        无 fragment 时返回 ("", 0, 0)。
        """
        if not self.fragments:
            return "", 0, 0
        for frag in self.fragments:
            if frag.trace_refs:
                return frag.file_path, frag.start_line, frag.end_line
        frag = self.fragments[0]
        return frag.file_path, frag.start_line, frag.end_line

    # ── 扩展操作 ──────────────────────────────────────────────

    def _fragment_for_trace(self, trace_idx: int) -> tuple:
        """返回 (index, fragment) — 包含指定 trace 的 fragment。"""
        for i, frag in enumerate(self.fragments):
            if trace_idx in frag.trace_refs:
                return i, frag
        return -1, None

    def expand_window(
        self,
        trace_idx: int,
        file_lines_cache: dict = None,
        before: int = 10,
        after: int = 10,
    ) -> "SlicedCode":
        """扩大指定 trace node 的上下文窗口。

        Args:
            trace_idx: 要扩展的 trace node 索引。
            file_lines_cache: {file_path: [line, ...]} 源文件行缓存。
            before: 向上扩展行数。
            after: 向下扩展行数。

        Returns:
            新 SlicedCode 实例。
        """
        idx, frag = self._fragment_for_trace(trace_idx)
        if frag is None:
            return self
        if frag.fragment_kind == "full_function":
            return self

        # 优先使用结构体边界，再使用 before/after 扩展
        has_struct = frag.struct_start_line > 0
        if has_struct:
            new_start = max(frag.struct_start_line, frag.start_line - before)
            new_end = min(frag.struct_end_line, frag.end_line + after)
        else:
            new_start = max(1, frag.start_line - before)
            new_end = frag.end_line + after

        # 检查是否已经是 full_function
        if has_struct and new_start == frag.struct_start_line and new_end == frag.struct_end_line:
            expanded = replace(
                frag,
                start_line=new_start,
                end_line=new_end,
                fragment_kind="full_function",
            )
        else:
            expanded = replace(frag, start_line=new_start, end_line=new_end)

        # 重读源码更新 code 文本
        if file_lines_cache:
            code_lines = _lookup_lines(file_lines_cache, frag.file_path, self.source_dir)
            if code_lines is not None:
                expanded = _recode_from_lines(expanded, code_lines)

        new_frags = list(self.fragments)
        new_frags[idx] = expanded
        return replace(self, fragments=new_frags)

    def expand_to_full_function(
        self, trace_idx: int, file_lines_cache: dict = None
    ) -> "SlicedCode":
        """将 context_window 升级为 full_function。

        需要 CodeFragment 中已保存 struct_start_line / struct_end_line。
        """
        idx, frag = self._fragment_for_trace(trace_idx)
        if frag is None:
            return self
        if frag.fragment_kind == "full_function":
            return self
        if frag.struct_start_line <= 0:
            return self  # 无结构体边界，无法扩展

        expanded = replace(
            frag,
            start_line=frag.struct_start_line,
            end_line=frag.struct_end_line,
            fragment_kind="full_function",
        )
        if file_lines_cache:
            code_lines = _lookup_lines(file_lines_cache, frag.file_path, self.source_dir)
            if code_lines is not None:
                expanded = _recode_from_lines(expanded, code_lines)

        new_frags = list(self.fragments)
        new_frags[idx] = expanded
        return replace(self, fragments=new_frags)


def _lookup_lines(cache: dict, file_path: str, source_dir: str) -> list | None:
    """在缓存中查找文件行，支持相对和绝对路径。"""
    if file_path in cache:
        return cache[file_path]
    import os
    abs_path = os.path.join(source_dir, file_path) if not os.path.isabs(file_path) else file_path
    if abs_path in cache:
        return cache[abs_path]
    return None


def _recode_from_lines(frag: CodeFragment, file_lines: list) -> CodeFragment:
    """根据 start_line / end_line 重读源码。"""
    lines = file_lines[frag.start_line - 1 : frag.end_line]
    return replace(frag, code="".join(lines))
