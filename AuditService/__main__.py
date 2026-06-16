"""AuditService CLI — 独立审计工具命令行入口

Usage:
    python -m AuditService \
        --source testcase/esc32_keil/source_code \
        --summary testcase/esc32_keil/codeslice_saga/function_summary.json \
        --sarif testcase/tmp/saga_output.sarif \
        --model flxa-omni-deepseek \
        --bugs 47-57
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import yaml

from AuditService import AuditConfig, AuditService
from agents.report_generator import ResultWriter
from llmtools.logger import setup_logging
from tools.BugCache import BugCache
from tools.sarif_to_buginfo import convert as sarif_to_buginfo

logger = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent.parent


def parse_bugs(spec: str) -> list[int]:
    """解析 --bugs 参数，支持 '47-57', '47', '47,50,53'。"""
    indices = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            indices.extend(range(int(a), int(b) + 1))
        else:
            indices.append(int(part))
    return indices


def _run_assistant_mode(service, bug_infos, args, output_path, cache):
    """Assistant mode: call LLM for each bug, write structured results."""
    writer = ResultWriter(output_path)

    for i, bug_info in enumerate(bug_infos):
        idx = parse_bugs(args.bugs)[i] if args.bugs else i

        if service.should_skip(bug_info.weak):
            logger.info("[%d] SKIP (true_positive by rule) %s (%s)", idx, bug_info.id, bug_info.weak)
            try:
                result = service.audit_skip(bug_info)
                writer.add(result)
            except Exception:
                logger.exception("[%d] Error slicing skip-rule %s", idx, bug_info.id)
                writer.add_error(bug_info.id, str(sys.exc_info()[1]))
            continue

        logger.info("[%d] Processing %s (%s)", idx, bug_info.id, bug_info.weak)

        try:
            result = service.audit(bug_info)
            writer.add(result)
            logger.info(
                "[%d] verdict=%s confidence=%d%% rounds=%d",
                idx, result.verdict, result.confidence_pct, result.rounds_used,
            )
        except Exception:
            logger.exception("[%d] Error processing %s", idx, bug_info.id)
            writer.add_error(bug_info.id, str(sys.exc_info()[1]))

    stats = writer.save()
    logger.info(
        "Done. %d TP, %d FP, %d skipped, %d errors. Avg confidence: %d%%.",
        stats["true_positives"], stats["false_positives"],
        stats["skipped"], stats["errors"], stats["avg_confidence_pct"],
    )
    if cache:
        logger.info("Cache hits: %d, total cached: %d", cache.hit_count, len(cache._data))


def _run_prompt_mode(service, bug_infos, args, output_path):
    """Prompt-only mode: generate prompts without calling LLM."""
    with open(output_path, "w", encoding="utf-8") as out:
        for i, bug_info in enumerate(bug_infos):
            idx = parse_bugs(args.bugs)[i] if args.bugs else i

            if service.should_skip(bug_info.weak):
                logger.info("[%d] SKIP %s (%s)", idx, bug_info.id, bug_info.weak)
                continue

            logger.info("[%d] Generating prompt for %s (%s)", idx, bug_info.id, bug_info.weak)

            try:
                prompt = service.generate_prompt(bug_info)
                out.write(prompt)
                out.write("\n" + "=" * 80 + "\n\n")
            except Exception:
                logger.exception("[%d] Error generating prompt for %s", idx, bug_info.id)

    logger.info("Prompts saved to %s", output_path)


def main():
    parser = argparse.ArgumentParser(
        description="LLM-based Security Audit Service",
    )
    parser.add_argument("--source", "-c", required=True, help="Source code root directory")
    parser.add_argument("--summary", "-s", required=True, help="function_summary.json path")
    parser.add_argument("--sarif", "-r", required=True, help="SARIF report file path")
    parser.add_argument("--model", "-m", default="flxa.yaml", help="Path to LLM config YAML file (e.g. 'flxa.yaml')")
    parser.add_argument("--mode", "-M", choices=["assistant", "prompt"], default="assistant",
                        help='Operation mode: "assistant" (call LLM) or "prompt" (generate prompt text only)')
    parser.add_argument("--bugs", "-b", default=None, help="Bug indices to audit, e.g. '47-57' or '47,50,53'")
    parser.add_argument("--output", "-o", default=None, help="Output JSON file path (default: stdout)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of bugs to process")
    parser.add_argument("--skip", nargs="*", default=None, help="Override skip weakness list")
    parser.add_argument("--bugid", default=None, help="Process only a specific bug ID (MD5)")
    parser.add_argument("--cache", default=None, help="Cache file path for resume/restart (JSON)")
    parser.add_argument("--fix", action="store_true", default=False,
                        help="Generate structured fix code via separate LLM call (default: text suggestion inline)")
    args = parser.parse_args()

    # Setup file logging
    output_path = Path(args.output) if args.output else BASE / "analysis_result.json"
    setup_logging(output_path.resolve().parent, Path(args.sarif))

    # ── 加载 LLM 配置（仅 assistant 模式） ──────────────────────────

    model_config = {}
    if args.mode == "assistant":
        model_path = Path(args.model) if args.model else BASE / "llm.yaml"
        if not model_path.is_absolute():
            model_path = BASE / model_path
        if not model_path.exists():
            logger.error("LLM config file not found: %s", model_path)
            sys.exit(1)
        llm = yaml.safe_load(model_path.read_text())["llm"]

        if "openai_api_base" in llm:
            provider = "openai"
            api_base = llm["openai_api_base"]
        elif "anthropic_api_base" in llm:
            provider = "anthropic"
            api_base = llm["anthropic_api_base"]
        else:
            logger.error("LLM config must have openai_api_base or anthropic_api_base")
            sys.exit(1)

        model_config = {
            "model": llm["model"],
            "api_base": api_base,
            "api_key": llm.get("api_key", ""),
            "provider": provider,
        }
        logger.info("Loaded LLM config: provider=%s, model=%s, api_base=%s",
                     provider, model_config["model"], model_config["api_base"])

    rules_path = BASE / "config" / "rules.json"
    weakness_des = {}
    if rules_path.exists():
        weakness_des = json.loads(rules_path.read_text())

    # ── 加载 SARIF → BugInfo ─────────────────────────────────

    sarif_path = Path(args.sarif)
    if not sarif_path.exists():
        logger.error("SARIF file not found: %s", sarif_path)
        sys.exit(1)
    bug_infos = sarif_to_buginfo(json.loads(sarif_path.read_text()))
    logger.info("Loaded %d bugs from SARIF", len(bug_infos))

    # ── 筛选 bugs ────────────────────────────────────────────

    if args.bugid:
        bug_infos = [b for b in bug_infos if b.id == args.bugid]
        if not bug_infos:
            logger.warning("No bug found with ID: %s", args.bugid)
            sys.exit(0)

    if args.bugs:
        indices = parse_bugs(args.bugs)
        selected = []
        for i in indices:
            if 0 <= i < len(bug_infos):
                selected.append(bug_infos[i])
            else:
                logger.warning("Bug index %d out of range (0-%d), skipping", i, len(bug_infos) - 1)
        bug_infos = selected
        logger.info("Selected %d bugs by index", len(bug_infos))

    if args.limit:
        bug_infos = bug_infos[:args.limit]

    # ── 缓存 ──────────────────────────────────────────────────

    cache = None
    if args.cache:
        cache = BugCache(Path(args.cache))
        logger.info("Cache: %d entries loaded", len(cache._data))

    # ── 构建 AuditService ────────────────────────────────────

    config = AuditConfig(
        source_dir=Path(args.source),
        summary_path=Path(args.summary),
        prompt_dir=BASE / "prompts",
        model_config=model_config,
        weakness_des=weakness_des,
        skip_weakness=args.skip,
        enable_fix=args.fix,
    )
    service = AuditService(config, cache=cache)

    # ── 逐条审计 / 生成 prompt ─────────────────────────────────────

    output_path = Path(args.output) if args.output else BASE / "analysis_result.json"

    if args.mode == "prompt":
        _run_prompt_mode(service, bug_infos, args, output_path)
    else:
        _run_assistant_mode(service, bug_infos, args, output_path, cache)


if __name__ == "__main__":
    main()
