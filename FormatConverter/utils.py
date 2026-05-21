"""共享工具函数"""

import os
import logging

logger = logging.getLogger(__name__)


def normalize_path(raw_path: str, source_dir: str) -> str | None:
    """
    将报告中的文件路径规范化为相对于 source_dir 的路径。
    验证文件存在，不存在时返回 None。

    策略：
    1. 去掉常见前缀（绝对路径驱动器、__src__code__/ 等）
    2. 从路径末尾向前缩短，逐级检查 source_dir 下是否存在对应文件
    3. 遍历 source_dir 搜索裸文件名
    """
    source_dir = os.path.abspath(source_dir)
    raw_path = raw_path.replace("\\", "/")

    # ---- 预处理：去掉已知前缀 ----
    cleaned = _strip_prefixes(raw_path)

    # ---- 从右向左逐级尝试匹配 ----
    # 例如 cleaned = "D:/project/newkeil/esc32_keil-master/src/binary.c"
    # 从右向左尝试: "src/binary.c", "esc32_keil-master/src/binary.c", ...
    parts = cleaned.strip("/").split("/")
    for i in range(len(parts)):
        candidate = "/".join(parts[i:])
        result = _find_in_source(candidate, source_dir)
        if result is not None:
            return result

    # ---- 遍历搜索裸文件名 ----
    basename = parts[-1] if parts else os.path.basename(cleaned)
    for root, _, files in os.walk(source_dir):
        if basename in files:
            full = os.path.join(root, basename)
            return os.path.relpath(full, source_dir).replace("\\", "/")

    return None


def _strip_prefixes(path: str) -> str:
    """去掉路径中的已知前缀"""
    # __src__code__/ 特殊前缀（CodeSense CDT）
    marker = "__src__code__/"
    if marker in path:
        path = path[path.index(marker) + len(marker):]

    # 去掉可能的绝对路径前缀
    # Unix: /home/user/project/... → 项目名...
    # 不做 os.path.isabs，因为我们可能在不同的 OS 上处理路径

    return path


def _find_in_source(relative: str, source_dir: str) -> str | None:
    """在 source_dir 及其子目录中查找 relative 对应的文件"""
    # 直接拼接
    candidate = os.path.join(source_dir, relative)
    if os.path.exists(candidate):
        return relative.replace("\\", "/")

    # 在 source_dir 的一级子目录中搜索
    try:
        for entry in os.listdir(source_dir):
            sub = os.path.join(source_dir, entry)
            if os.path.isdir(sub):
                candidate = os.path.join(sub, relative)
                if os.path.exists(candidate):
                    result = os.path.relpath(candidate, source_dir).replace("\\", "/")
                    return result
    except OSError:
        pass

    return None
