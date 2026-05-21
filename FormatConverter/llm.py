"""LLM 客户端封装（可选能力）

当前为占位实现。后续可接入具体 LLM 后端。
"""

import logging

logger = logging.getLogger(__name__)


class LLMClient:
    """LLM 客户端接口。FormatConverter 的 LLM 能力通过此类注入。"""

    def generate(self, prompt: str) -> str:
        raise NotImplementedError
