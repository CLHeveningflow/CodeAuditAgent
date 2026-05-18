import argparse
import os
import sys
import json
import logging
from llmtools.Agent import BasicAssistant
from tools import TraceSlice, ParseBugReport
from tools.DoxygenParser import DoxygenParser
from tools.TreeSitterSummarizer import TreeSitterSummarizer, detect_language

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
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

def generate_prompts_only(args, weakness_des):
    """
    Generates and prints prompts for LLM without calling the API.
    """
    logger.info("Running in Prompt Generation Mode")
    
    if not os.path.exists(args.parser_output):
        logger.error(f"Parser output not found: {args.parser_output}. Please run with --doxyparse first or provide valid file.")
        return

    # Load data
    data = TraceSlice.read_json_to_dict(args.parser_output)
    bug_infos = ParseBugReport.parse_bug_info_onetrace(args.report)
    
    # Load base prompt template
    base_prompt = ""
    prompt_dir_full = os.path.join(os.path.dirname(os.path.abspath(__file__)), args.prompt_dir)
    
    # Try to find prompt files
    prompt_files = []
    if os.path.exists(prompt_dir_full):
        default_prompt = os.path.join(prompt_dir_full, 'analysis_all.txt')
        if os.path.exists(default_prompt):
            prompt_files = [default_prompt]
        else:
            prompt_files = [os.path.join(prompt_dir_full, f) for f in os.listdir(prompt_dir_full) if f.endswith('.txt')]
    
    for p_file in prompt_files:
        try:
            with open(p_file, 'r', encoding='utf-8') as f:
                base_prompt += f.read() + "\n\n"
        except Exception as e:
            logger.warning(f"Failed to read prompt file {p_file}: {e}")

    bug_cnt = 0
    
    # Output file or stdout
    out_stream = sys.stdout
    if args.output and args.output != 'analysis_result.json': # Don't overwrite default json with text
        try:
            out_stream = open(args.output, 'w', encoding='utf-8')
        except Exception as e:
            logger.error(f"Failed to open output file {args.output}: {e}")
            return

    # Skip list
    skip_weakness = args.skip_weakness if args.skip_weakness else BasicAssistant.SKIP_WEAKNESS

    # Filter by bugid if provided
    target_bugs = bug_infos
    if args.bugid:
        target_bugs = [b for b in bug_infos if b.id == args.bugid]
        if not target_bugs:
            logger.warning(f"No bug found with ID: {args.bugid}")
            return

    for bug_info in target_bugs:
        if bug_info.weak in skip_weakness:
            continue
            
        if args.limit and bug_cnt >= args.limit:
            break
            
        bug_cnt += 1
        
        try:
            # 1. Get Code Slice
            trace_nodes = TraceSlice.getTraceFunFromBugInfo(bug_info=bug_info, source_dirc=args.source)
            code = TraceSlice.get_slice_code(data, trace_nodes)
            
            # 2. Get Defect Description
            defect_desc_list = weakness_des.get(bug_info.weak, [bug_info.weak])
            defect_desc = ': '.join(defect_desc_list) if isinstance(defect_desc_list, list) else str(defect_desc_list)
            
            # 3. Construct Final Prompt
            analysis_request = (
                f'代码片段分析的缺陷类型为: {defect_desc} '
                f'代码片段中，假定跟着注释 "// trace" 的代码行是程序的实际执行流。代码片段如下:\n{code}'
            )
            
            full_prompt = f"{base_prompt}\n\n--- Bug ID: {bug_info.id} ---\n{analysis_request}\n"
            
            # 4. Output
            print(full_prompt, file=out_stream)
            print("="*80 + "\n", file=out_stream)
            
        except Exception as e:
            logger.error(f"Error generating prompt for bug {bug_info.id}: {e}")

    if out_stream != sys.stdout:
        out_stream.close()
        logger.info(f"Prompts saved to {args.output}")

def main():
    parser = argparse.ArgumentParser(description="LLM-based Static Analysis Audit Tool")
    
    # Mode selection
    parser.add_argument('--mode', '-m', choices=['assistant', 'prompt'], default='assistant', 
                        help='Operation mode: "assistant" (call LLM) or "prompt" (generate prompt text only)')

    # Path arguments
    parser.add_argument('--source', '-c', required=True, help='Directory of source code (absolute path)')
    parser.add_argument('--report', '-x', required=True, help='Path to bug report XML file')
    parser.add_argument('--output', '-o', default='analysis_result.json', help='Output file (JSON for assistant, Text for prompt)')
    parser.add_argument('--parser-output', '-s', default='function_summary.json', help='Path to function summary JSON (doxyparse output)')
    
    # Parser selection
    parser.add_argument('--parser', choices=['doxygen', 'tree-sitter'], default='doxygen',
                        help='Parsing backend: "doxygen" (default) or "tree-sitter"')
    parser.add_argument('--language', '-l', choices=['c', 'cpp', 'go', 'python', 'java'], default='c',
                        help='Language for tree-sitter parser (default: c)')

    # Doxyparse arguments
    parser.add_argument('--doxyparse', help='Path to doxyparse executable')
    parser.add_argument('--doxyparse-nopre', help='Path to doxyparse-no-pre executable')
    parser.add_argument('--force-parse', action='store_true', help='Force re-parsing of source code even if summary exists')
    
    # LLM arguments
    parser.add_argument('--model', default='DeepSeek', help='Model config name from llm.json')
    parser.add_argument('--prompt-dir', default='prompt', help='Directory containing prompts')
    
    # Analysis arguments
    parser.add_argument('--limit', type=int, help='Limit number of bugs to process')
    parser.add_argument('--skip-weakness', nargs='*', help='List of weakness types to skip (overrides default)')
    parser.add_argument('--bugid', help='Process only a specific bug ID (MD5)')
    
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    
    # 1. Load Configurations
    llm_config_path = os.path.join(base_dir, 'llm.json')
    rules_path = os.path.join(base_dir, 'rules.json')
    
    weakness_des = load_json_config(rules_path)
    if not weakness_des:
        logger.warning("Rules file not found or invalid. Weakness descriptions might be missing.")
        weakness_des = {}

    # 2. Run Parser if needed (Common for both modes)
    if args.force_parse or not os.path.exists(args.parser_output):
        if args.parser == 'tree-sitter':
            logger.info(f"Running TreeSitterSummarizer (language={args.language})...")
            try:
                summarizer = TreeSitterSummarizer(language=args.language)
                summarizer.process(args.source, args.parser_output)
            except Exception as e:
                logger.error(f"Tree-sitter parsing failed: {e}")
                sys.exit(1)
        elif not args.doxyparse:
            if not os.path.exists(args.parser_output):
                logger.error("Parser output (function summary) not found and --doxyparse not provided.")
                sys.exit(1)
        else:
            logger.info("Running DoxygenParser...")
            parser_tool = DoxygenParser(args.doxyparse, args.doxyparse_nopre)
            try:
                parser_tool.process(args.source, args.parser_output)
            except Exception as e:
                logger.error(f"Parsing failed: {e}")
                sys.exit(1)
    else:
        logger.info(f"Using existing function summary: {args.parser_output}")

    # 3. Dispatch based on mode
    if args.mode == 'prompt':
        generate_prompts_only(args, weakness_des)
        sys.exit(0)

    # --- Assistant Mode Setup ---
    llm_configs = load_json_config(llm_config_path)
    if not llm_configs:
        logger.error("Could not load llm.json")
        sys.exit(1)
        
    if args.model not in llm_configs:
        logger.error(f"Model '{args.model}' not found in {llm_config_path}. Available: {list(llm_configs.keys())}")
        sys.exit(1)
    
    llm_model_config = llm_configs[args.model]
    
    # Try to find prompts
    prompt_path = []
    prompt_dir_full = os.path.join(base_dir, args.prompt_dir)
    if os.path.exists(prompt_dir_full):
        default_prompt = os.path.join(prompt_dir_full, 'analysis_all.txt')
        if os.path.exists(default_prompt):
            prompt_path = default_prompt
        else:
            prompt_path = [os.path.join(prompt_dir_full, f) for f in os.listdir(prompt_dir_full) if f.endswith('.txt')]
    
    if not prompt_path:
        logger.error(f"No prompt files found in {prompt_dir_full}")
        sys.exit(1)

    logger.info(f"Initializing Assistant with model {args.model}")
    
    kwargs = {}
    if args.skip_weakness:
        kwargs['skip_weakness'] = args.skip_weakness

    try:
        assistant = BasicAssistant(
            llm_openai_model=llm_model_config,
            prompts_path=prompt_path,
            bug_report=args.report,
            weakness_des=weakness_des,
            **kwargs
        )
        
        # Filter bug_infos if bugid is provided (Assistant Mode too)
        if args.bugid:
             assistant.bug_infos = [b for b in assistant.bug_infos if b.id == args.bugid]
             if not assistant.bug_infos:
                 logger.warning(f"No bug found with ID: {args.bugid}")
                 sys.exit(0)

        assistant.analysis_all(
            source_dirc=args.source,
            function_summary=args.parser_output,
            output_file=args.output,
            limit=args.limit
        )
        
    except Exception as e:
        logger.error(f"Analysis failed: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
