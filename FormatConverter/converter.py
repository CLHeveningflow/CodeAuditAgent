"""FormatConverter 主类

编排三步流程：格式识别 → 脚本匹配 → 执行转换 → SARIF
"""

import logging

from .detector import detect, UnknownFormatError
from .resolver import resolve, NoConverterError
from .executor import execute, ConversionError

logger = logging.getLogger(__name__)


class FormatConverter:
    """SAST 报告格式转换器。

    核心路径不依赖 LLM。LLM 作为可选注入，仅在兜底时使用。

    Usage:
        fc = FormatConverter()
        sarif = fc.convert("report.xml", "/path/to/source")
    """

    def __init__(self, llm_client=None):
        self.llm = llm_client

    def convert(self, report_path: str, source_dir: str) -> dict:
        """将 SAST 报告转换为 SARIF JSON。

        Args:
            report_path: 报告文件路径
            source_dir: 被扫描项目的源码根目录
            format_hint: 用户指定的格式 ID（可选，跳过检测）

        Returns:
            SARIF v2.1.0 JSON dict

        Raises:
            UnknownFormatError: 无法识别格式
            NoConverterError: 无转换脚本
            ConversionError: 脚本执行失败
        """
        logger.info(f"FormatConverter: processing {report_path}")

        format_id = detect(report_path, self.llm)
        logger.info(f"Detected format: {format_id}")

        script_path = resolve(format_id, self.llm)

        sarif = execute(script_path, report_path, source_dir)
        logger.info("FormatConverter: conversion complete")
        return sarif
