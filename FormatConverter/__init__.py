"""FormatConverter — 独立的 SAST 报告格式转换服务。

将任意静态分析工具的报告通过 SARIF 中间格式统一转换。
LLM 为可选注入依赖，核心路径不依赖 LLM。
"""

from .converter import FormatConverter
from .detector import UnknownFormatError
from .resolver import NoConverterError
from .executor import ConversionError

__all__ = [
    "FormatConverter",
    "UnknownFormatError",
    "NoConverterError",
    "ConversionError",
]
