import logging
from abc import ABC, abstractmethod
from typing import Optional
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class PipelineState(BaseModel):
    """Metadata carrier between pipeline stages. Large data stays on disk."""

    # Config
    source_dir: str = ""
    bug_report_path: str = ""
    output_path: str = "analysis_result.json"

    # Pre-computed intermediate files (skip Stage 1/2 when set)
    summary_path: Optional[str] = None
    sarif_path: Optional[str] = None
    llm_model_config: dict = Field(default_factory=dict)
    prompts_path: list = Field(default_factory=list)
    weakness_des: dict = Field(default_factory=dict)
    skip_weakness: list = Field(default_factory=list)
    limit: Optional[int] = None
    bugid: Optional[str] = None
    mode: str = "assistant"  # "assistant" | "prompt"
    prompt_dir: str = "prompt"

    # Stage 1: Source Summarization
    parser_output_path: str = "function_summary.json"
    language: Optional[str] = None  # None = auto-detect
    parser_backend: str = "tree-sitter"  # "tree-sitter" | "doxygen"
    doxyparse_path: Optional[str] = None
    doxyparse_nopre_path: Optional[str] = None
    force_parse: bool = False

    # Stage 2: Report Parsing
    bug_infos: list = Field(default_factory=list)
    bug_count: int = 0

    # Stage 3: Code Slicing metadata
    summary_format: Optional[str] = None  # detected: "tree-sitter" | "doxygen"

    # Stage 4-5: Results
    processed_count: int = 0
    result_count: int = 0

    # Orchestration
    current_stage: int = 0
    errors: list = Field(default_factory=list)

    def filter_by_bugid(self, bug_infos: list) -> list:
        """Filter a list by self.bugid, logging if nothing matches."""
        if not self.bugid:
            return bug_infos
        filtered = [b for b in bug_infos if b.id == self.bugid]
        if not filtered:
            logger.warning("No bug found with ID: %s", self.bugid)
        return filtered


class BaseAgent(ABC):
    """Minimal lifecycle: init receives state, run returns modified state."""

    def __init__(self, state: PipelineState):
        self.state = state

    @abstractmethod
    def run(self) -> PipelineState:
        """Execute this agent's stage. Return the mutated state."""
        ...
