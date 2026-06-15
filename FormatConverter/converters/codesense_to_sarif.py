"""CodeSense XML → SARIF v2.1.0 转换脚本

支持两种 UbiSec CodeSense 报告格式：
- 旧版 (3.3.10.2): CDT_output.xml
- 新版 (3.7.2.20): saga_output.xml, project.axf_*.xml

Usage:
    python codesense_to_sarif.py <report.xml> --source-dir <dir>
"""

import argparse
import json
import logging
import os
import sys
import xml.etree.ElementTree as ET

_script_dir = os.path.dirname(os.path.abspath(__file__))
_formatconv_dir = os.path.dirname(_script_dir)
if _formatconv_dir not in sys.path:
    sys.path.insert(0, _formatconv_dir)
_project_root = os.path.dirname(_formatconv_dir)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from FormatConverter.utils import normalize_path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 新版 Level → SARIF level 映射
_LEVEL_MAP = {"5": "error", "3": "warning", "1": "note"}


def _xml_text(elem, default=""):
    return elem.text.strip() if elem is not None and elem.text else default


def _attr(elem, *names):
    """依次尝试多个属性名，返回第一个存在的值"""
    for name in names:
        val = elem.get(name)
        if val is not None:
            return val
    return ""


def _bug_info_attrs(info_elem):
    """提取 Bug/Info 或 TraceNode/Info 的属性，兼容新旧版大小写差异"""
    return {
        "file": _attr(info_elem, "file"),
        "line": int(_attr(info_elem, "line") or 0),
        "endLine": int(_attr(info_elem, "endLine", "endline") or 0),
        "column": int(_attr(info_elem, "column") or 0),
        "endColumn": int(_attr(info_elem, "endColumn", "endcolumn") or 0),
    }


def _parse_bugs(root):
    """解析 CodeSense XML，兼容新旧两种格式"""
    bugs = []
    for bug_elem in root.findall(".//Bug"):
        bug = {
            "id": bug_elem.get("id", ""),
            "file": "",
            "line": 0,
            "endLine": 0,
            "column": 0,
            "endColumn": 0,
            "sink_start_line": -1,
            "sink_end_line": -1,
            "weak": "",
            "kingdom": "",
            "category": "",
            "cwe": "",
            "level": "",
            "bug_key": "",
            "info": [],
        }

        # Bug > Info (缺陷主位置)
        info_elem = bug_elem.find("Info")
        if info_elem is not None:
            attrs = _bug_info_attrs(info_elem)
            bug.update(attrs)

        # Bug > Key (新版，Bug级摘要，通常为空)
        key_elem = bug_elem.find("Key")
        if key_elem is not None:
            bug["bug_key"] = (key_elem.text or "").strip()

        # Bug > Rule
        rule_elem = bug_elem.find("Rule")
        if rule_elem is not None:
            bug["weak"] = _attr(rule_elem, "weak")
            bug["kingdom"] = _attr(rule_elem, "kingdom")
            bug["category"] = _attr(rule_elem, "category")
            bug["cwe"] = _attr(rule_elem, "cwe")

        # Bug > Level (新版: 5=High, 3=Mid, 1=Low)
        level_elem = bug_elem.find("Level")
        if level_elem is not None and level_elem.text:
            bug["level"] = level_elem.text.strip()

        # Bug > SinkFun (缺陷所在函数范围)
        sink = bug_elem.find("SinkFun")
        if sink is not None:
            sl = _attr(sink, "line")
            el = _attr(sink, "endline")
            bug["sink_start_line"] = int(sl) if sl else -1
            bug["sink_end_line"] = int(el) if el else -1

        # Bug > TraceInfos
        trace_infos = bug_elem.find("TraceInfos")
        if trace_infos is not None:
            for trace_node in trace_infos.findall("TraceNode"):
                for info in trace_node.findall("Info"):
                    attrs = _bug_info_attrs(info)
                    node = {
                        **attrs,
                        "fun": _attr(info_elem if info_elem is not None else info, "type"),
                        "api": _attr(info, "api"),
                        "edge": _attr(info, "edge"),
                        "srcsnk": _attr(info, "srcsnk"),
                        "key": "",
                        "description": "",
                    }
                    # TraceNode > Info > Key
                    tk = info.find("Key")
                    if tk is not None and tk.text:
                        node["key"] = tk.text.strip()
                    # TraceNode > Info > Description (新版，详细中文描述)
                    td = info.find("Description")
                    if td is not None and td.text:
                        node["description"] = td.text.strip()
                    bug["info"].append(node)

        bugs.append(bug)
    return bugs


def _build_message(bug):
    """构建缺陷消息文本：优先 Description，其次 Key，再次 bug_key"""
    for node in bug.get("info", []):
        if node.get("description"):
            return node["description"]
        if node.get("key"):
            return node["key"]
    if bug.get("bug_key"):
        return bug["bug_key"]
    return ""


def _build_code_flow(bug, source_dir):
    """将 TraceNode 列表转换为 SARIF threadFlowLocations"""
    locations = []
    for i, node in enumerate(bug.get("info", [])):
        uri = normalize_path(node["file"], source_dir)
        if uri is None:
            uri = node["file"]

        func_name = node.get("api") or ""
        desc = node.get("description") or node.get("key") or ""

        region = {"startLine": node["line"]}
        if node["endLine"]:
            region["endLine"] = node["endLine"]
        if node["column"]:
            region["startColumn"] = node["column"]
        if node["endColumn"]:
            region["endColumn"] = node["endColumn"]

        loc = {
            "location": {
                "physicalLocation": {
                    "artifactLocation": {"uri": uri},
                    "region": region,
                },
                "message": {
                    "text": desc,
                    "function": func_name,
                },
            },
            "nestingLevel": 0,
        }
        locations.append(loc)
    return locations


def convert(report_path, source_dir):
    tree = ET.parse(report_path)
    root = tree.getroot()

    # 检测工具版本（旧版/新版均为 UbiSec CodeSense）
    tool_name = "CodeSense"
    tag = root.tag
    if "}" in tag:
        tag = tag.split("}", 1)[1]
    if tag != "UbiSec":
        tool_name = tag

    bugs = _parse_bugs(root)

    results = []
    artifacts = {}
    skipped = 0
    for bug in bugs:
        rel_path = normalize_path(bug["file"], source_dir)
        if rel_path is None:
            logger.warning(
                f"File not found in source_dir, skipping bug {bug['id']}: {bug['file']}"
            )
            skipped += 1
            continue

        artifacts[rel_path] = None

        # 主位置：使用 Bug Info 的行列（缺陷实际位置），非 SinkFun 函数范围
        region = {"startLine": bug["line"]}
        if bug["endLine"]:
            region["endLine"] = bug["endLine"]
        if bug["column"]:
            region["startColumn"] = bug["column"]
        if bug["endColumn"]:
            region["endColumn"] = bug["endColumn"]

        # 构建 codeFlows
        code_flow = _build_code_flow(bug, source_dir)

        result = {
            "ruleId": bug["weak"],
            "message": {"text": bug["weak"]},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": rel_path},
                        "region": region,
                    }
                }
            ],
            "partialFingerprints": {"primary": bug["id"]},
        }

        # 严重等级 (新版 Level)
        sarif_level = _LEVEL_MAP.get(bug["level"])
        if sarif_level:
            result["level"] = sarif_level

        # CWE 标签
        cwe_id = bug.get("cwe", "")
        if cwe_id:
            result.setdefault("taxa", []).append({"id": cwe_id})

        if code_flow:
            result["codeFlows"] = [{"threadFlows": [{"locations": code_flow}]}]

        results.append(result)

    logger.info(f"Converted {len(results)} bugs, skipped {skipped}")

    return {
        "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": tool_name,
                        "informationUri": "https://codesense.com",
                    }
                },
                "artifacts": [
                    {"location": {"uri": uri}} for uri in sorted(artifacts.keys())
                ],
                "results": results,
            }
        ],
    }


def main():
    parser = argparse.ArgumentParser(description="Convert CodeSense XML to SARIF")
    parser.add_argument("report", help="Path to CodeSense XML report")
    parser.add_argument("--source-dir", "-s", required=True)
    args = parser.parse_args()

    sarif = convert(args.report, args.source_dir)
    json.dump(sarif, sys.stdout, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
