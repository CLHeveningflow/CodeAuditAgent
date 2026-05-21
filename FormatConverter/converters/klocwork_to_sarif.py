"""Klocwork JSON → SARIF v2.1.0 转换脚本

Usage:
    python klocwork_to_sarif.py <report.json> --source-dir <dir>
"""

import argparse
import json
import logging
import os
import sys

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


def convert(report_path, source_dir):
    with open(report_path, "r", encoding="utf-8", errors="replace") as f:
        data = json.load(f)

    results = []
    artifacts = {}
    skipped = 0
    for item in data:
        item_id = str(item.get("id", ""))
        filepath = item.get("file", "")
        line = item.get("line", 0)
        code = item.get("code", "")
        message = item.get("message", "")

        rel_path = normalize_path(filepath, source_dir)
        if rel_path is None:
            logger.warning(
                f"File not found in source_dir, skipping issue {item_id}: {filepath}"
            )
            skipped += 1
            continue

        artifacts[rel_path] = None

        # Build codeFlows from trace.traceBlocks
        code_flow = _build_code_flow(item.get("trace", {}).get("traceBlocks", []), source_dir)

        result = {
            "ruleId": code,
            "message": {"text": message},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": rel_path},
                        "region": {
                            "startLine": line,
                        },
                    }
                }
            ],
            "partialFingerprints": {"primary": item_id},
        }
        if code_flow:
            result["codeFlows"] = [{"threadFlows": [{"locations": code_flow}]}]

        results.append(result)

    logger.info(f"Converted {len(results)} issues, skipped {skipped}")

    return {
        "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "Klocwork",
                        "informationUri": "https://www.perforce.com/products/klocwork",
                    }
                },
                "artifacts": [
                    {"location": {"uri": uri}} for uri in sorted(artifacts.keys())
                ],
                "results": results,
            }
        ],
    }


def _build_code_flow(trace_blocks, source_dir):
    locations = []
    for block in trace_blocks:
        filepath = block.get("file", "")
        uri = normalize_path(filepath, source_dir)
        if uri is None:
            uri = filepath
        for line_info in block.get("lines", []):
            loc = {
                "location": {
                    "physicalLocation": {
                        "artifactLocation": {"uri": uri},
                        "region": {
                            "startLine": line_info.get("line", 0),
                        },
                    },
                    "message": {
                        "text": line_info.get("text", ""),
                    },
                }
            }
            locations.append(loc)
    return locations


def main():
    parser = argparse.ArgumentParser(description="Convert Klocwork JSON to SARIF")
    parser.add_argument("report", help="Path to Klocwork JSON report")
    parser.add_argument("--source-dir", "-s", required=True)
    args = parser.parse_args()

    sarif = convert(args.report, args.source_dir)
    json.dump(sarif, sys.stdout, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
