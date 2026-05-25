"""SourceSummarizer — 独立源码摘要模块

将源码目录解析为 function_summary.json，支持 tree-sitter 和 doxygen 两种后端。

Python API:
    from SourceSummarizer import SourceSummarizer

    summarizer = SourceSummarizer(backend="tree-sitter")
    summarizer.summarize("/path/to/src", "function_summary.json")

CLI:
    python -m SourceSummarizer /path/to/src --output function_summary.json
"""

from .treesitter import (
    TreeSitterSummarizer,
    find_structure_by_line,
    find_structures_by_line,
    detect_language,
    LANGUAGE_CONFIG,
)
from .doxygen import DoxygenParser


class SourceSummarizer:
    """源码结构摘要器，封装 tree-sitter 和 doxygen 后端。

    Usage:
        ss = SourceSummarizer(backend="tree-sitter", language=None)
        lang = ss.summarize(source_dir, output_path, force=False)
    """

    def __init__(
        self,
        backend="tree-sitter",
        language=None,
        doxyparse_path=None,
        doxyparse_nopre_path=None,
    ):
        if backend not in ("tree-sitter", "doxygen"):
            raise ValueError(f"Unknown backend: {backend}. Use 'tree-sitter' or 'doxygen'.")
        self.backend = backend
        self.language = language
        self.doxyparse_path = doxyparse_path
        self.doxyparse_nopre_path = doxyparse_nopre_path
        self.detected_language = None

    def summarize(self, source_dir, output_path, force=False):
        """解析源码目录，输出 function_summary.json。

        Args:
            source_dir: 源码目录路径。
            output_path: 输出 JSON 路径。
            force: 即使输出文件已存在也重新解析。

        Returns:
            detected_language: 检测到的语言（tree-sitter 后端），或 "c"（doxygen 后端）。
        """
        import os

        if not force and os.path.exists(output_path):
            import logging
            logging.getLogger(__name__).info(f"Using cached summary: {output_path}")
            return self.detected_language

        if self.backend == "tree-sitter":
            return self._summarize_treesitter(source_dir, output_path)
        else:
            return self._summarize_doxygen(source_dir, output_path)

    def _summarize_treesitter(self, source_dir, output_path):
        if self.language is not None:
            lang = self.language
        else:
            lang = detect_language(source_dir)

        self.detected_language = lang

        summarizer = TreeSitterSummarizer(language=lang)
        summarizer.process(source_dir, output_path)
        return lang

    def _summarize_doxygen(self, source_dir, output_path):
        if not self.doxyparse_path:
            raise ValueError("Doxygen backend requires --doxyparse path")

        self.detected_language = "c"

        parser = DoxygenParser(self.doxyparse_path, self.doxyparse_nopre_path)
        parser.process(source_dir, output_path)
        return "c"
