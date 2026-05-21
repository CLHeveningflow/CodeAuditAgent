"""Step 1: 格式识别

分层检测策略：
1. XML 启发式 — 检查根元素
2. JSON 内容特征 — 检查特定字段
3. 文件特征模式 — 文件名匹配
4. LLM 兜底（可选）
"""

import json
import logging
import os
import xml.etree.ElementTree as ET

logger = logging.getLogger(__name__)


class UnknownFormatError(Exception):
    """无法识别报告格式"""
    def __init__(self, report_path: str):
        self.report_path = report_path
        super().__init__(f"Cannot detect format of report: {report_path}")


def detect(report_path: str, llm_client=None) -> str:
    """识别 SAST 报告格式，返回 format_id。

    Args:
        report_path: 报告文件路径
        llm_client: LLM 客户端（可选，用于兜底识别）

    Returns:
        format_id: "codesense" | "coverity" | "klocwork" | ...

    Raises:
        UnknownFormatError: 无法识别且无 LLM 兜底
    """
    ext = os.path.splitext(report_path)[1].lower()
    basename = os.path.basename(report_path).lower()

    # ---- XML 文件 ----
    if ext == ".xml":
        result = _detect_xml(report_path)
        if result:
            return result

    # ---- JSON 文件 ----
    if ext == ".json":
        result = _detect_json(report_path)
        if result:
            return result

    # ---- 文件名模式 ----
    if "coverity" in basename:
        return "coverity"
    if "klockwork" in basename or "kw_" in basename:
        return "klocwork"
    if "semgrep" in basename:
        return "semgrep"

    # ---- LLM 兜底 ----
    if llm_client:
        return _llm_detect(report_path, llm_client)

    raise UnknownFormatError(report_path)


def _detect_xml(report_path: str) -> str | None:
    """检测 XML 报告格式"""
    try:
        tree = ET.parse(report_path)
        root = tree.getroot()
        tag = root.tag.lower() if "}" not in root.tag else root.tag.split("}", 1)[1]
    except ET.ParseError:
        return None

    # CodeSense / UbiSec 格式: <UbiSec>, <BugCollection>, <Results>
    if tag in ("ubisec", "bugcollection"):
        return "codesense"
    if root.find(".//Bug") is not None and root.find(".//TraceInfos") is not None:
        return "codesense"
    if root.find(".//Bug") is not None and root.find(".//Rule") is not None:
        return "codesense"

    return None


def _detect_json(report_path: str) -> str | None:
    """检测 JSON 报告格式"""
    try:
        with open(report_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None

    # Coverity: {"type": "Coverity issues", "issues": [...]}
    if isinstance(data, dict):
        if data.get("type") == "Coverity issues":
            return "coverity"
        if "issues" in data and isinstance(data["issues"], list):
            if data["issues"] and "checkerName" in data["issues"][0]:
                return "coverity"

    # Klocwork: [{..., "code": "...", "taxonomies": [...]}, ...]
    if isinstance(data, list) and len(data) > 0:
        item = data[0]
        if isinstance(item, dict) and "code" in item and "taxonomies" in item:
            return "klocwork"

    # Semgrep: {"results": [...], "errors": [...]}
    if isinstance(data, dict) and "results" in data and "errors" in data:
        return "semgrep"

    return None


def _llm_detect(report_path: str, llm_client) -> str:
    """LLM 兜底识别"""
    with open(report_path, "r", encoding="utf-8", errors="replace") as f:
        sample = f.read(4096)
    prompt = (
        "Identify the SAST tool or report format of the following content. "
        "Reply with a single lowercase format ID (e.g., 'codesense', 'coverity', "
        "'klocwork', 'semgrep').\n\n"
        f"{sample}"
    )
    try:
        result = llm_client.generate(prompt).strip().lower()
        logger.info(f"LLM detected format: {result}")
        return result
    except Exception as e:
        logger.warning(f"LLM detection failed: {e}")
        raise UnknownFormatError(report_path)
