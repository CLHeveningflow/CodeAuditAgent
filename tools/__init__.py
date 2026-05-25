from .DetectInfo import Bug_Info, Slice
from .ParseBugReport import parse_bug_info_onetrace
from .TraceSlice import get_slice_code, getTraceFunFromBugInfo, read_json_to_dict

# Compatibility re-exports: these have moved to SourceSummarizer/
from SourceSummarizer.treesitter import (
    TreeSitterSummarizer,
    find_structure_by_line,
    find_structures_by_line,
    detect_language,
    LANGUAGE_CONFIG,
)
from SourceSummarizer.doxygen import DoxygenParser
