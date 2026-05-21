import os
import logging

from .base import PipelineState
from llmtools.Agent import BasicAssistant

logger = logging.getLogger(__name__)


class PromptBuilderAgent:

    def __init__(self, state: PipelineState):
        self.state = state
        self.skip_weakness = state.skip_weakness or BasicAssistant.SKIP_WEAKNESS

    def load_base_prompt(self, prompt_dir: str, base_dir: str) -> str:
        prompt_dir_full = os.path.join(base_dir, prompt_dir)
        base_prompt = ""

        if not os.path.exists(prompt_dir_full):
            return base_prompt

        default_prompt = os.path.join(prompt_dir_full, "analysis_all.txt")
        if os.path.exists(default_prompt):
            prompt_files = [default_prompt]
        else:
            prompt_files = [
                os.path.join(prompt_dir_full, f)
                for f in os.listdir(prompt_dir_full)
                if f.endswith(".txt")
            ]

        for p_file in prompt_files:
            try:
                with open(p_file, "r", encoding="utf-8") as f:
                    base_prompt += f.read() + "\n\n"
            except Exception as e:
                logger.warning(f"Failed to read prompt file {p_file}: {e}")

        return base_prompt

    def build_analysis_request(self, defect_desc: str, code: str) -> str:
        return (
            f"代码片段分析的缺陷类型为: {defect_desc}, "
            f'代码片段中，假定跟着注释 "// trace" 的代码行是程序的实际执行流。代码片段如下:\n{code}'
        )

    def get_defect_description(self, weakness: str) -> str:
        desc_list = self.state.weakness_des.get(weakness, [weakness])
        return ": ".join(desc_list) if isinstance(desc_list, list) else str(desc_list)

    def should_skip(self, weakness: str) -> bool:
        return weakness in self.skip_weakness
