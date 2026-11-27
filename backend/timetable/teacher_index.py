"""老師查詢：彙整全校各系報告中「建議搬動」的課，依老師建立索引（純函式，可單獨測試）。"""
import json
from pathlib import Path


def merge_moves(report_dir, scenario: str) -> list:
    """全校去重後的搬動清單（同一門課 ids 相同者跨系合開只算一次，depts 列出所有出現的系所）。"""
    merged: dict[str, dict] = {}
    for p in sorted(Path(report_dir).glob(f"*_{scenario}.json")):
        try:
            rep = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rep, dict) or "moves" not in rep or rep.get("scenario", scenario) != scenario:
            continue
        dept = rep.get("dept") or p.stem.rsplit("_", 1)[0]
        for m in rep["moves"]:
            key = "/".join(m.get("ids", []))
            if key not in merged:
                merged[key] = {**m, "depts": []}
            else:
                have = merged[key]
                if not have.get("classes") and m.get("classes"):
                    have["classes"] = m["classes"]
            if dept not in merged[key]["depts"]:
                merged[key]["depts"].append(dept)
    return list(merged.values())


def build_index(report_dir, scenario: str) -> dict:
    """回傳 {老師: [move + depts]}。"""
    index: dict[str, list] = {}
    for m in merge_moves(report_dir, scenario):
        for t in m.get("teachers", []):
            index.setdefault(t, []).append(m)
    return index


def search(index: dict, name: str) -> list:
    """老師姓名子字串比對（忽略空白）；回傳去重後的 move 清單。"""
    q = "".join((name or "").split())
    if not q:
        return []
    out, seen = [], set()
    for t, ms in index.items():
        if q in "".join(t.split()):
            for m in ms:
                k = "/".join(m.get("ids", []))
                if k not in seen:
                    seen.add(k)
                    out.append(m)
    return out
