#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-python3}"
INTERMEDIATE_DIR=""
SOURCE_DIR=""
REPORT_PATH=""
OUTPUT_PATH="analysis_result.json"
BACKEND="tree-sitter"
LANGUAGE=""
DOXYPARSE=""
DOXYPARSE_NOPRE=""
FORCE_PARSE=""
MODE="assistant"
MODEL="DeepSeek"
PROMPT_DIR="prompts"
PASSTHROUGH_ARGS=()

usage() {
    cat <<EOF
Usage: $0 --source <dir> --report <path> [options]

3-step CodeAuditAgent pipeline orchestration:
  1. SourceSummarizer  → function_summary.json
  2. FormatConverter   → report.sarif
  3. Analysis          → final audit report

Required:
  --source, -c <dir>       Source code directory
  --report, -x <path>      SAST report file (XML/JSON)

Options:
  --intermediate-dir <dir> Directory for intermediate files (default: temp dir)
  --output, -o <path>      Final output path (default: analysis_result.json)
  --parser <backend>       Parsing backend: tree-sitter (default) or doxygen
  --language, -l <lang>    Language hint: c, cpp, go, python, java
  --doxyparse <path>       Path to doxyparse binary
  --doxyparse-nopre <path> Path to doxyparse-no-preprocessing binary
  --force-parse            Force re-parse even if cache exists
  --mode, -m <mode>        Analysis mode: assistant (default) or prompt
  --model <name>           Model config name from llm.json (default: DeepSeek)
  --prompt-dir <dir>       Prompt directory (default: prompts)
  --limit <n>              Limit number of bugs to process
  --bugid <id>             Process only a specific bug ID
  --skip-weakness <list>   Weakness types to skip
  -h, --help               Show this help
EOF
    exit 0
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --source|-c)
            SOURCE_DIR="$2"; shift 2 ;;
        --report|-x)
            REPORT_PATH="$2"; shift 2 ;;
        --intermediate-dir)
            INTERMEDIATE_DIR="$2"; shift 2 ;;
        --output|-o)
            OUTPUT_PATH="$2"; shift 2 ;;
        --parser)
            BACKEND="$2"; shift 2 ;;
        --language|-l)
            LANGUAGE="$2"; shift 2 ;;
        --doxyparse)
            DOXYPARSE="$2"; shift 2 ;;
        --doxyparse-nopre)
            DOXYPARSE_NOPRE="$2"; shift 2 ;;
        --force-parse)
            FORCE_PARSE="--force"; shift ;;
        --mode|-m)
            MODE="$2"; shift 2 ;;
        --model)
            MODEL="$2"; shift 2 ;;
        --prompt-dir)
            PROMPT_DIR="$2"; shift 2 ;;
        --limit|--bugid|--skip-weakness)
            PASSTHROUGH_ARGS+=("$1" "$2"); shift 2 ;;
        -h|--help)
            usage ;;
        *)
            echo "Unknown option: $1" >&2
            usage ;;
    esac
done

# Validation
if [ -z "$SOURCE_DIR" ]; then
    echo "Error: --source is required" >&2
    exit 1
fi
if [ -z "$REPORT_PATH" ]; then
    echo "Error: --report is required" >&2
    exit 1
fi
if [ -z "$INTERMEDIATE_DIR" ]; then
    INTERMEDIATE_DIR="$(mktemp -d)"
    echo "Using temporary intermediate dir: $INTERMEDIATE_DIR"
fi
mkdir -p "$INTERMEDIATE_DIR"

cd "$SCRIPT_DIR"

# Step 1: Source Summarization
echo "=== Step 1/3: Source Summarization ==="
LANG_ARG=""
if [ -n "$LANGUAGE" ]; then
    LANG_ARG="--language $LANGUAGE"
fi
DOXY_ARGS=""
if [ -n "$DOXYPARSE" ]; then
    DOXY_ARGS="--doxyparse $DOXYPARSE"
fi
if [ -n "$DOXYPARSE_NOPRE" ]; then
    DOXY_ARGS="$DOXY_ARGS --doxyparse-nopre $DOXYPARSE_NOPRE"
fi
# shellcheck disable=SC2086
$PYTHON -m SourceSummarizer "$SOURCE_DIR" \
    --output "$INTERMEDIATE_DIR/function_summary.json" \
    --backend "$BACKEND" \
    $LANG_ARG \
    $DOXY_ARGS \
    $FORCE_PARSE

# Step 2: Format Conversion
echo "=== Step 2/3: Format Conversion ==="
$PYTHON -m FormatConverter "$REPORT_PATH" \
    --source-dir "$SOURCE_DIR" \
    -o "$INTERMEDIATE_DIR/report.sarif"

# Step 3: LLM Analysis
echo "=== Step 3/3: LLM Analysis ==="
$PYTHON Analysis.py \
    --source "$SOURCE_DIR" \
    --summary "$INTERMEDIATE_DIR/function_summary.json" \
    --sarif "$INTERMEDIATE_DIR/report.sarif" \
    --output "$OUTPUT_PATH" \
    --mode "$MODE" \
    --model "$MODEL" \
    --prompt-dir "$PROMPT_DIR" \
    "${PASSTHROUGH_ARGS[@]}"

echo "=== Complete. Results: $OUTPUT_PATH, Intermediate: $INTERMEDIATE_DIR ==="
