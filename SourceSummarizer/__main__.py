"""SourceSummarizer CLI

Usage:
    python -m SourceSummarizer <source_dir> [options]

Examples:
    python -m SourceSummarizer ./src --output summary.json
    python -m SourceSummarizer ./src --backend doxygen --doxyparse /usr/local/bin/doxyparse
    python -m SourceSummarizer ./src --language cpp --force
"""

import argparse
import logging
import os
import sys

from . import SourceSummarizer

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def main():
    parser = argparse.ArgumentParser(
        description="SourceSummarizer — 源码结构摘要工具",
    )
    parser.add_argument(
        "source_dir",
        help="源码目录路径",
    )
    parser.add_argument(
        "--output", "-o",
        default="function_summary.json",
        help="输出 JSON 文件路径（默认: function_summary.json）",
    )
    parser.add_argument(
        "--backend",
        choices=["tree-sitter", "doxygen"],
        default="tree-sitter",
        help="解析后端（默认: tree-sitter）",
    )
    parser.add_argument(
        "--language", "-l",
        choices=["c", "cpp", "go", "python", "java"],
        default=None,
        help="指定语言（tree-sitter 后端，默认自动检测）",
    )
    parser.add_argument(
        "--doxyparse",
        default=None,
        help="doxyparse 可执行文件路径（doxygen 后端必需）",
    )
    parser.add_argument(
        "--doxyparse-nopre",
        default=None,
        help="doxyparse-no-preprocessing 可执行文件路径（doxygen 后端可选）",
    )
    parser.add_argument(
        "--force", "-f",
        action="store_true",
        help="强制重新解析（忽略缓存）",
    )

    args = parser.parse_args()

    if not os.path.isdir(args.source_dir):
        print(f"Error: source directory not found: {args.source_dir}", file=sys.stderr)
        sys.exit(1)

    summarizer = SourceSummarizer(
        backend=args.backend,
        language=args.language,
        doxyparse_path=args.doxyparse,
        doxyparse_nopre_path=args.doxyparse_nopre,
    )

    try:
        lang = summarizer.summarize(args.source_dir, args.output, force=args.force)
        print(f"Language: {lang}")
        print(f"Output: {os.path.abspath(args.output)}")
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
