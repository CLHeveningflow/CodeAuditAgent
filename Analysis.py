import argparse
import os
import sys
import json
import logging
from pathlib import Path

from agents.base import PipelineState
from agents.orchestrator import AnalysisOrchestrator
from llmtools.logger import setup_logging

logger = logging.getLogger(__name__)


def load_json_config(file_path):
    if not os.path.exists(file_path):
        logger.error(f"Config file not found: {file_path}")
        return None
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error loading {file_path}: {e}")
        return None


def resolve_prompts(base_dir: str, prompt_dir: str) -> list:
    """Resolve prompt directory to a list of absolute prompt file paths."""
    prompt_paths = []
    prompt_dir_full = os.path.join(base_dir, prompt_dir)
    if not os.path.exists(prompt_dir_full):
        return prompt_paths

    default_prompt = os.path.join(prompt_dir_full, 'analysis_all.txt')
    if os.path.exists(default_prompt):
        prompt_paths = [default_prompt]
    else:
        prompt_paths = [
            os.path.join(prompt_dir_full, f)
            for f in os.listdir(prompt_dir_full)
            if f.endswith('.txt')
        ]
    return prompt_paths


def main():
    parser = argparse.ArgumentParser(description="LLM-based Static Analysis Audit Tool")

    # Mode selection
    parser.add_argument('--mode', '-m', choices=['assistant', 'prompt'], default='assistant',
                        help='Operation mode: "assistant" (call LLM) or "prompt" (generate prompt text only)')

    # Path arguments
    parser.add_argument('--source', '-c', required=False, help='Directory of source code (absolute path)')
    parser.add_argument('--report', '-x', required=False, help='Path to bug report XML file')
    parser.add_argument('--output', '-o', default='analysis_result.json',
                        help='Output file (JSON for assistant, Text for prompt)')
    parser.add_argument('--parser-output', '-s', default='function_summary.json',
                        help='Path to function summary JSON')
    parser.add_argument('--summary', default=None,
                        help='Path to pre-computed function_summary.json (skips Stage 1)')
    parser.add_argument('--sarif', default=None,
                        help='Path to pre-computed SARIF JSON (skips Stage 2)')

    # Parser selection
    parser.add_argument('--parser', choices=['doxygen', 'tree-sitter'], default='tree-sitter',
                        help='Parsing backend: "tree-sitter" (default) or "doxygen"')
    parser.add_argument('--language', '-l', choices=['c', 'cpp', 'go', 'python', 'java'], default=None,
                        help='Language for tree-sitter parser (auto-detect if not specified)')

    # Doxyparse arguments
    parser.add_argument('--doxyparse', help='Path to doxyparse executable')
    parser.add_argument('--doxyparse-nopre', help='Path to doxyparse-no-pre executable')
    parser.add_argument('--force-parse', action='store_true',
                        help='Force re-parsing of source code even if summary exists')

    # LLM arguments
    parser.add_argument('--model', help='Model config name from llm.json')
    parser.add_argument('--prompt-dir', default='prompts', help='Directory containing prompts')

    # Analysis arguments
    parser.add_argument('--limit', type=int, help='Limit number of bugs to process')
    parser.add_argument('--skip-weakness', nargs='*',
                        help='List of weakness types to skip (overrides default)')
    parser.add_argument('--rule-template', default='config/rules.json',
                        help='Path to rule template JSON (keyed by rule ID)')
    parser.add_argument('--bugid', help='Process only a specific bug ID (MD5)')

    args = parser.parse_args()

    # Setup file logging
    output_dir = Path(args.output).resolve().parent
    sarif_path = args.sarif or args.report or "audit"
    setup_logging(output_dir, Path(sarif_path))

    # Validate conditional requirements
    if not args.source:
        parser.error("--source is required")
    if not args.report and not args.sarif:
        parser.error("either --report or --sarif must be provided")
    if args.summary and not os.path.exists(args.summary):
        logger.error(f"Summary file not found: {args.summary}")
        sys.exit(1)
    if args.sarif and not os.path.exists(args.sarif):
        logger.error(f"SARIF file not found: {args.sarif}")
        sys.exit(1)

    base_dir = os.path.dirname(os.path.abspath(__file__))

    # Load rule template
    rules_path = os.path.join(base_dir, args.rule_template)
    weakness_des = load_json_config(rules_path)
    if not weakness_des:
        logger.warning("Rule template not found or invalid at %s. Weakness descriptions might be missing.", rules_path)
        weakness_des = {}

    # Resolve prompts
    prompt_paths = resolve_prompts(base_dir, args.prompt_dir)

    # Load LLM config (assistant mode only)
    llm_model_config = {}
    if args.mode == 'assistant':
        llm_configs = load_json_config(os.path.join(base_dir, 'llm.json'))
        if not llm_configs:
            logger.error("Could not load llm.json")
            sys.exit(1)
        if args.model not in llm_configs:
            logger.error(
                f"Model '{args.model}' not found in llm.json. "
                f"Available: {list(llm_configs.keys())}"
            )
            sys.exit(1)
        llm_model_config = llm_configs[args.model]

        if not prompt_paths:
            prompt_dir_full = os.path.join(base_dir, args.prompt_dir)
            logger.error(f"No prompt files found in {prompt_dir_full}")
            sys.exit(1)

    # Build PipelineState
    state = PipelineState(
        source_dir=args.source,
        bug_report_path=args.report or "",
        output_path=args.output,
        parser_output_path=args.parser_output,
        summary_path=args.summary,
        sarif_path=args.sarif,
        parser_backend=args.parser,
        language=args.language,
        force_parse=args.force_parse,
        doxyparse_path=args.doxyparse,
        doxyparse_nopre_path=args.doxyparse_nopre,
        limit=args.limit,
        bugid=args.bugid,
        skip_weakness=args.skip_weakness or [],
        mode=args.mode,
        prompt_dir=args.prompt_dir,
        prompts_path=prompt_paths,
        llm_model_config=llm_model_config,
        weakness_des=weakness_des,
    )

    orch = AnalysisOrchestrator(state)

    try:
        if args.mode == 'prompt':
            orch.run_prompt_only()
        else:
            orch.run()
    except Exception as e:
        logger.error(f"Pipeline failed: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
