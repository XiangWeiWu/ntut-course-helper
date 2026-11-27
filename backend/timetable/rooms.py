"""教室資料：大樓、估計容量、實驗室，以及各課程歷年用過的教室（110-1～115-1，共 11 學期）。

依據（已用資料查證）：
- 一般課常換教室：歷年開過 ≥3 次的 2,026 門一般課中，只有 336 門每次都在同一間 → 同棟大樓內換教室可行。
- 實驗／實習課有場地限制：182 門開過 ≥2 次的實驗實習課中 73 門每次都在同一間，其餘也只在少數幾間輪替
  → 只能排在「該課程代碼歷年用過的教室」。
- 實驗室：歷年使用中實驗／實習類課程 ≥ 60%（且至少用過 3 次）的教室，共約 30 間；一般課不排進實驗室。
- 容量：教室歷年最多容納過的人數（下界估計；含加簽）。

換教室規則（allowed_rooms）：
- 一門課登錄多間教室（講堂＋實驗室，資料沒寫哪個時段用哪間）或沒有教室 → 不換。
- 實驗／實習類課程、或目前在實驗室上課 → 只能用該課程代碼歷年用過的教室。
- 一般課 → 同一棟大樓、非實驗室、估計容量 ≥ 目前選課人數的教室；取容量最接近的前幾間（避免大教室被小班佔用）。
"""
from __future__ import annotations

import gzip
import json
import re
from collections import Counter, defaultdict
from functools import lru_cache

from backend.config import CURRENT_TERM
from backend.domain.courses import from_raw
from backend.ingest.load import RAW, SNAPSHOT, _prev_terms, _raw_courses

LAB = re.compile(r"實驗|實習|實作|工廠|專題製作|實務專題|工作室")
LAB_SHARE, LAB_MIN_USES, MAX_CANDIDATES = 0.6, 3, 8


def building(room: str) -> str:
    """「六教327」→「六教」；「分子B05」→「分子」；「科研大樓1222」→「科研大樓」；沒有數字的（演講廳）自成一棟。"""
    m = re.match(r"^(.*?)(B?\d|[A-Z]\d)", room)
    return m.group(1) if m and m.group(1) else room


def build_catalog(year=CURRENT_TERM[0], sem=CURRENT_TERM[1], terms=11) -> dict:
    uses, labs, cap = Counter(), Counter(), defaultdict(int)
    code_rooms: dict[str, set] = defaultdict(set)
    for y, s in [(year, sem)] + _prev_terms(year, sem, terms - 1):
        try:
            raw = _raw_courses(y, s)
        except FileNotFoundError:
            continue
        for x in raw:
            c = from_raw(x)
            if not c.mask or not c.classrooms:
                continue
            for r in c.classrooms:
                uses[r] += 1
                labs[r] += bool(LAB.search(c.name))
                cap[r] = max(cap[r], c.people)
            if len(c.classrooms) == 1:
                code_rooms[c.code].add(c.classrooms[0])
    lab_rooms = sorted(r for r in uses if uses[r] >= LAB_MIN_USES and labs[r] / uses[r] >= LAB_SHARE)
    return {"capacity": dict(cap), "lab_rooms": lab_rooms,
            "code_rooms": {k: sorted(v) for k, v in code_rooms.items()}}


@lru_cache(maxsize=1)
def catalog() -> dict:
    if (RAW / str(CURRENT_TERM[0]) / str(CURRENT_TERM[1]) / "main.json").exists():
        return build_catalog()
    p = SNAPSHOT / "rooms.json.gz"
    if p.exists():
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f)
    return {"capacity": {}, "lab_rooms": [], "code_rooms": {}}


def write_snapshot():
    with gzip.open(SNAPSHOT / "rooms.json.gz", "wt", encoding="utf-8") as f:
        json.dump(build_catalog(), f, ensure_ascii=False, separators=(",", ":"))


def is_restricted(name: str, room: str) -> bool:
    return bool(LAB.search(name)) or room in set(catalog()["lab_rooms"])


def allowed_rooms(name: str, code: str, rooms: list[str], need: int, current_rooms: set[str]) -> list[str]:
    """可以排的教室（第一個一定是目前教室）。current_rooms：本學期存在的教室（避免排到已不存在的教室）。"""
    if len(rooms) != 1:
        return []
    cur = rooms[0]
    cat = catalog()
    if is_restricted(name, cur):
        hist = [r for r in cat["code_rooms"].get(code, []) if r in current_rooms and r != cur]
        return [cur] + sorted(hist)
    labs = set(cat["lab_rooms"])
    cap = cat["capacity"]
    b = building(cur)
    cands = [r for r in current_rooms if r != cur and building(r) == b and r not in labs and cap.get(r, 0) >= need]
    cands.sort(key=lambda r: (cap.get(r, 0), r))       # 容量最接近需求的優先
    return [cur] + cands[:MAX_CANDIDATES - 1]
