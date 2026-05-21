"""FormatConverter CLI 入口

Usage:
    python -m FormatConverter <report_path> --source-dir <dir> [-o output.sarif]
"""

import argparse
import json
import sys

from .converter import FormatConverter


def main():
    parser = argparse.ArgumentParser(
        description="Convert a SAST report to SARIF format"
    )
    parser.add_argument("report", help="Path to the SAST report file")
    parser.add_argument(
        "--source-dir", "-s", required=True,
        help="Root directory of the scanned source code"
    )
    parser.add_argument(
        "--output", "-o", default=None,
        help="Output SARIF file path (default: stdout)"
    )
    parser.add_argument(
        "--format", "-f", default=None,
        help="Force a specific format ID (bypass detection)"
    )
    args = parser.parse_args()

    fc = FormatConverter()
    try:
        sarif = fc.convert(args.report, args.source_dir)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    output = args.output
    if output:
        with open(output, "w", encoding="utf-8") as f:
            json.dump(sarif, f, indent=2, ensure_ascii=False)
        print(f"SARIF written to {output}")
    else:
        json.dump(sarif, sys.stdout, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
