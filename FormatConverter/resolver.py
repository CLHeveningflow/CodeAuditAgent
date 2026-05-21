"""Step 2: 脚本解析

根据格式 ID 查找对应的转换脚本。无脚本时通过 LLM 生成（Demo）。
"""

import os
import logging

logger = logging.getLogger(__name__)

SCRIPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "converters")


class NoConverterError(Exception):
    """无可用转换脚本且无 LLM 兜底"""
    def __init__(self, format_id: str):
        self.format_id = format_id
        super().__init__(f"No converter script found for format '{format_id}'")


def resolve(format_id: str, llm_client=None) -> str:
    """根据 format_id 查找转换脚本路径。

    Args:
        format_id: 格式标识符（如 "codesense", "coverity", "klocwork"）
        llm_client: LLM 客户端（可选，用于生成脚本）

    Returns:
        转换脚本的绝对路径

    Raises:
        NoConverterError: 无脚本且无 LLM
    """
    script_path = os.path.join(SCRIPT_DIR, f"{format_id}_to_sarif.py")
    if os.path.exists(script_path):
        logger.info(f"Found converter script: {script_path}")
        return script_path

    if llm_client:
        return _generate_script(format_id, llm_client)

    raise NoConverterError(format_id)


def _generate_script(format_id: str, llm_client) -> str:
    """[Demo] 通过 LLM 生成转换脚本"""
    logger.info(f"[Demo] Generating converter script for '{format_id}' via LLM...")
    prompt = _build_generation_prompt(format_id)
    code = llm_client.generate(prompt)
    script_path = os.path.join(SCRIPT_DIR, f"{format_id}_to_sarif.py")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write("# auto-generated, review required\n")
        f.write(code)
    logger.info(f"Generated script saved: {script_path}")
    return script_path


def _build_generation_prompt(format_id: str) -> str:
    return f"""Write a Python script that converts a {format_id} static analysis report to SARIF v2.1.0 JSON format.
The script should accept: python <script> <report_path> --source-dir <source_dir>
Output: valid SARIF v2.1.0 JSON on stdout.
Use `from FormatConverter.utils import normalize_path` to normalize file paths.
"""
