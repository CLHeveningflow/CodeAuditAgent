"""SARIF v2.1.0 → Bug_Info 纯脚本

确定性字段映射，无 LLM 依赖。
位于 LLMSA 架构层，依赖 tools.DetectInfo 领域模型。

Usage:
    from tools.sarif_to_buginfo import convert
    bug_infos = convert(sarif_dict)
"""

import logging
import uuid

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)


# ---- 字段映射: SARIF → Bug_Info ----

def convert(sarif: dict) -> list:
    """将 SARIF JSON dict 转换为 Bug_Info 对象列表。

    Args:
        sarif: SARIF v2.1.0 JSON dict

    Returns:
        Bug_Info 对象列表
    """
    bug_infos = []
    runs = sarif.get("runs", [])
    for run in runs:
        results = run.get("results", [])
        for result in results:
            bug = _map_result_to_buginfo(result)
            if bug:
                bug_infos.append(bug)
    logger.info(f"SARIF → Bug_Info: mapped {len(bug_infos)} results")
    return bug_infos


def _map_result_to_buginfo(result: dict):
    from tools.DetectInfo import Bug_Info, Trace_Node

    bug_id = result.get("id", "")
    if not bug_id:
        fp = result.get("partialFingerprints", {})
        bug_id = fp.get("primary", str(uuid.uuid4()))

    weakness = result.get("ruleId", "")

    # 主位置
    locations = result.get("locations", [])
    if locations:
        loc = locations[0]
        pl = loc.get("physicalLocation", {})
        file_path = pl.get("artifactLocation", {}).get("uri", "")
        region = pl.get("region", {})
        sink_start = region.get("startLine", -1)
        sink_end = region.get("endLine", sink_start)
    else:
        file_path = ""
        sink_start = -1
        sink_end = -1

    # codeFlows → Trace_Node list
    code_flows = result.get("codeFlows", [])
    trace_nodes = []
    if code_flows:
        for thread_flow in code_flows[0].get("threadFlows", []):
            for tfl in thread_flow.get("locations", []):
                node = _map_thread_flow_location_to_trace_node(tfl)
                if node:
                    trace_nodes.append(node)

    return Bug_Info(
        id=bug_id,
        file_path=file_path,
        sink_start_line=sink_start,
        sink_end_line=sink_end,
        weak=weakness,
        info=trace_nodes,
    )


def _map_thread_flow_location_to_trace_node(tfl: dict):
    from tools.DetectInfo import Trace_Node

    loc = tfl.get("location", {})
    pl = loc.get("physicalLocation", {})
    al = pl.get("artifactLocation", {})
    region = pl.get("region", {})
    msg = loc.get("message", {}) or {}

    file_uri = al.get("uri", "")
    line_num = region.get("startLine", 0)
    fun = msg.get("text", "")

    snippet = region.get("snippet", {})
    if snippet and not fun:
        fun = snippet.get("text", "")

    info_text = msg.get("text", "")
    nesting = tfl.get("nestingLevel", 0)
    inter = nesting > 0

    return Trace_Node(
        file=file_uri,
        line=line_num,
        fun=fun,
        info=info_text,
        inter=inter,
    )
