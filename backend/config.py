"""全站「目前學期」設定：換學期只需設定環境變數 NTUT_TERM（例：NTUT_TERM=115-2），不必改程式。"""
from __future__ import annotations

import os
import re


def parse_term(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d{2,3})-([12])\s*", s or "")
    if not m:
        raise ValueError(f"NTUT_TERM 格式錯誤：{s!r}，應為「學年-學期」，例如 115-1 或 115-2（學期只能是 1 或 2）")
    return int(m.group(1)), int(m.group(2))


CURRENT_TERM: tuple[int, int] = parse_term(os.environ.get("NTUT_TERM") or "115-1")
CURRENT_YEAR, CURRENT_SEM = CURRENT_TERM


def term_label(term: tuple[int, int] | None = None) -> str:
    y, s = term or CURRENT_TERM
    return f"{y}-{s}"
