"""Step 3: 脚本执行

通过 subprocess 调用转换脚本，返回 SARIF JSON。
"""

import json
import logging
import subprocess
import sys

logger = logging.getLogger(__name__)


class ConversionError(Exception):
    """脚本执行失败"""
    def __init__(self, script_path: str, stderr: str):
        self.script_path = script_path
        self.stderr = stderr
        super().__init__(f"Conversion script failed: {script_path}\n{stderr}")


def execute(script_path: str, report_path: str, source_dir: str, timeout: int = 30) -> dict:
    """执行转换脚本并返回 SARIF dict。

    Args:
        script_path: 转换脚本路径
        report_path: 报告文件路径
        source_dir: 源码根目录
        timeout: 超时秒数

    Returns:
        SARIF JSON dict

    Raises:
        ConversionError: 脚本执行失败
    """
    cmd = [sys.executable, script_path, report_path, "--source-dir", source_dir]
    logger.info(f"Running: {' '.join(cmd)}")

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ConversionError(script_path, f"Timed out after {timeout}s")

    if result.returncode != 0:
        raise ConversionError(script_path, result.stderr)

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise ConversionError(script_path, f"Invalid JSON output: {e}")
