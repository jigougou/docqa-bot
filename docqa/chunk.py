"""按段落或句末切块；使用原文下标保留相邻块的重叠。"""

import re
from bisect import bisect_right


def chunk_text(text: str, size: int = 400, overlap: int = 80) -> list[str]:
    if size <= 0 or not 0 <= overlap < size:
        raise ValueError("size 必须为正数，overlap 必须满足 0 <= overlap < size")
    if not text.strip():
        return []
    boundaries = [match.end() for match in re.finditer(r"[。！？!?；\n]+", text)]
    paragraphs = [match.end() for match in re.finditer(r"\n\s*\n", text)]
    chunks = []
    start = 0
    while start < len(text):
        limit = min(start + size, len(text))
        end = limit
        if limit < len(text):
            # 断点必须超过重叠长度，否则下次无法向前推进。
            for candidates in (paragraphs, boundaries):
                index = bisect_right(candidates, limit) - 1
                if index >= 0 and candidates[index] > start + overlap:
                    end = candidates[index]
                    break
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return chunks
