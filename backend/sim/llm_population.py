"""全母體 LLM 代理人（Haiku）：約 5,400 名模擬學生各自排出選修志願，再跑北科選課機制，與實際修課人數比較。

流程
1. build：與階段一相同的母體（seed 0）。每人的候選課（皆不與本班必修衝堂）：
   本系選修（年級相符優先，最多 12）＋通識／博雅隨機 10 門＋本系以外「最有興趣的兩個系」或隨機他系 4 門。
   以精簡格式寫成 reports/sim_llm_pop/batch_XXX.txt（每批 100 人），交給 LLM 子代理。
2. LLM（子代理）輸出 reports/sim_llm_pop/out_XXX.txt，每行「sid:課號,課號,...」（最多 8 門，依志願排序）。
3. evaluate：檢查有效性（只收候選課號），以「志願順位」當效用跑選課機制（名額、衝堂、學分、加簽皆同），
   各課選上人數與實際人數比較；對照組：
   - RUM（同樣的候選課）：α 由 114-1 校準後移轉（樣本外，與 LLM 一樣沒看過 115-1 人數）
   - 天真基準：沿用上一學年同課號＋教師的人數
限制：候選課是抽樣的（每門課只出現在部分學生的清單），所以模擬人數會系統性偏低；比較重點是排序（Spearman）
與兩種代理人在「相同限制」下的差別，而不是絕對人數。

python -m backend.sim.llm_population build
python -m backend.sim.llm_population evaluate
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter

import numpy as np

from backend.config import CURRENT_TERM
from backend.ingest.load import ROOT, load_term
from backend.timetable.check import time_text
from .mechanisms.base import Seat
from .mechanisms.ntut import NTUTConfig, run_ntut
from .population import generate
from .utility import Betas, elective_pool

D = ROOT / "reports" / "sim_llm_pop"
BATCH = 100


def _lvl(x):
    return "很討厭" if x > 1.2 else ("有點討厭" if x > 0.6 else "不在意")


def candidates(courses, seed=0):
    by_id = {c.id: c for c in courses}
    students = generate(courses, np.random.default_rng(seed), 1.0)
    pool = elective_pool(courses)
    rng = np.random.default_rng(seed + 100)
    out = []
    for s in students:
        m = 0
        for i in s.required:
            m |= by_id[i].mask
        ok = [f for f in pool.feats if not (f.mask & m)]
        own = [f for f in ok if f.dept == s.dept and not f.general]
        own.sort(key=lambda f: (0 if (not f.grades or s.grade in f.grades) else 1, rng.random()))
        gen = [f for f in ok if f.general]
        top = [d for d, _ in sorted(((d, x) for d, x in s.dept_interest.items() if d != s.dept), key=lambda t: -t[1])[:2]]
        oth = [f for f in ok if f.dept in top and not f.general] or [f for f in ok if f.dept not in (None, s.dept) and not f.general]
        pick = lambda L, k: [L[i] for i in sorted(rng.choice(len(L), min(k, len(L)), replace=False))] if L else []
        C = own[:12] + pick(gen, 10) + pick(oth, 4)
        budget = max(0.0, s.credit_target - sum(by_id[i].credit for i in s.required))
        out.append((s, C, budget, top))
    return out


def build(courses=None):
    courses = courses or list(load_term(*CURRENT_TERM))
    by_id = {c.id: c for c in courses}
    D.mkdir(parents=True, exist_ok=True)
    rows = candidates(courses)
    meta = {}
    for b in range(0, len(rows), BATCH):
        lines = []
        for s, C, budget, top in rows[b:b + BATCH]:
            lines.append(f"## {s.sid}｜{s.home_class}｜{s.grade}年級｜選修預算{budget:.0f}學分｜早八:{_lvl(s.early_aversion)}｜"
                         f"晚上:{_lvl(s.evening_aversion)}｜英語授課:{'偏好' if s.english_pref > 0.3 else ('排斥' if s.english_pref < -0.3 else '普通')}"
                         f"｜有興趣的他系:{'、'.join(top)}")
            for f in C:
                c = by_id[f.id]
                tag = "通識" if f.general else (f.dept or "")
                lines.append(f"{f.id} {c.name}［{tag}］{time_text(c.time)} {f.credit:g}學分{' 英語' if f.english else ''}")
            meta[s.sid] = {"cands": [f.id for f in C], "budget": budget}
        (D / f"batch_{b // BATCH:03d}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (D / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(len(rows), "人；", (len(rows) + BATCH - 1) // BATCH, "批")


def parse_outputs() -> tuple[dict[int, list[str]], dict]:
    meta = {int(k): v for k, v in json.loads((D / "meta.json").read_text(encoding="utf-8")).items()}
    ranks, stat = {}, Counter()
    for p in sorted(D.glob("out_*.txt")):
        for line in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*#*\s*(\d+)\s*[:：]\s*(.*)$", line)
            if not m:
                continue
            sid = int(m.group(1))
            if sid not in meta:
                stat["unknown_sid"] += 1
                continue
            ids = [x for x in re.findall(r"\d{5,7}", m.group(2))]
            ok = [x for x in dict.fromkeys(ids) if x in set(meta[sid]["cands"])]
            stat["invalid_ids"] += len([x for x in ids if x not in set(meta[sid]["cands"])])
            ranks[sid] = ok[:8]
    stat["students_with_output"] = len(ranks)
    stat["students_total"] = len(meta)
    stat["missing"] = len(meta) - len(ranks)
    stat["empty"] = sum(1 for v in ranks.values() if not v)
    return ranks, dict(stat) | {"meta": meta}


def _simulate(courses, students, wishlists, seed=0):
    by_id = {c.id: c for c in courses}
    pool = elective_pool(courses)
    seats = {f.id: Seat(f.id, max(1, round(by_id[f.id].capacity)), f.credit, f.mask, dept=f.dept, general=f.general)
             for f in pool.feats}
    base, budgets = {}, {}
    for s in students:
        m = 0
        for i in s.required:
            m |= by_id[i].mask
        base[s.sid] = m
        budgets[s.sid] = max(0.0, s.credit_target - sum(by_id[i].credit for i in s.required))
    wl = {s.sid: wishlists.get(s.sid, []) for s in students}
    out = run_ntut(students, wl, seats, base, budgets, np.random.default_rng(seed + 7), NTUTConfig())
    return Counter(c for v in out.enrolled.values() for c in v)


def evaluate(seeds=(0, 1, 2)) -> dict:
    from .calibrate import alpha_by_code, calibrate, transfer
    courses = list(load_term(*CURRENT_TERM))
    by_id = {c.id: c for c in courses}
    ranks, stat = parse_outputs()
    meta = stat.pop("meta")
    students = generate(courses, np.random.default_rng(0), 1.0)
    llm_wl = {sid: [(cid, float(9 - i)) for i, cid in enumerate(r)] for sid, r in ranks.items()}
    # RUM（同樣的候選課）：α 由去年同學期校準後移轉（樣本外）
    train = (CURRENT_TERM[0] - 1, CURRENT_TERM[1])
    a_test = transfer(alpha_by_code(*train, calibrate(*train, verbose=False)), *CURRENT_TERM)
    pool = elective_pool(courses, a_test)
    b = Betas()
    res = {"stat": stat, "seeds": list(seeds)}
    sims = {"LLM": Counter(), "RUM": Counter()}
    for sd in seeds:
        rng = np.random.default_rng(sd)
        rum_wl = {}
        for s in students:
            if s.sid not in ranks:                    # 只比較兩邊都有的學生
                continue
            v = pool.systematic(s, b)
            ids = meta[s.sid]["cands"]
            u = [v[pool.index[i]] + b.noise * rng.gumbel() for i in ids]
            rum_wl[s.sid] = [(ids[j], float(u[j])) for j in np.argsort(u)[::-1] if u[j] > b.outside][:8]
        for k, wl in (("LLM", llm_wl), ("RUM", rum_wl)):
            for cid, n in _simulate(courses, students, wl, sd).items():
                sims[k][cid] += n / len(seeds)
    prev = {}
    for c in load_term(*train):
        prev[f"{c.code}|{'、'.join(c.teachers)}"] = c.people
    offered = Counter(i for sid in ranks for i in meta[sid]["cands"])
    rows = []
    for f in pool.feats:
        c = by_id[f.id]
        if offered[f.id] == 0:
            continue
        rows.append({"id": f.id, "name": c.name, "obs": c.people, "llm": sims["LLM"][f.id], "rum": sims["RUM"][f.id],
                     "base": prev.get(f"{c.code}|{'、'.join(c.teachers)}"), "in_lists": offered[f.id],
                     "general": f.general})

    def sp(a, b):
        import pandas as pd
        return float(pd.Series(a).rank().corr(pd.Series(b).rank()))
    obs = [r["obs"] for r in rows]
    res["courses"] = len(rows)
    res["spearman_vs_actual"] = {"LLM": sp([r["llm"] for r in rows], obs), "RUM（去年校準）": sp([r["rum"] for r in rows], obs)}
    seen = [r for r in rows if r["base"] is not None]
    res["seen_courses"] = len(seen)
    res["spearman_vs_actual_seen"] = {"LLM": sp([r["llm"] for r in seen], [r["obs"] for r in seen]),
                                      "RUM（去年校準）": sp([r["rum"] for r in seen], [r["obs"] for r in seen]),
                                      "沿用去年人數": sp([r["base"] for r in seen], [r["obs"] for r in seen])}
    res["total_enrolled"] = {"LLM": sum(r["llm"] for r in rows), "RUM": sum(r["rum"] for r in rows),
                             "實際（大學部＋其他）": sum(obs)}
    res["llm_choice_stats"] = {"mean_listed": float(np.mean([len(v) for v in ranks.values()])) if ranks else 0,
                               "first_choice_general_share": float(np.mean([pool.feats[pool.index[r[0]]].general
                                                                            for r in ranks.values() if r]))}
    res["by_category"] = {}
    for name, g in (("系所選修", False), ("通識／博雅", True)):
        sub = [r for r in rows if r["general"] == g]
        res["by_category"][name] = {"courses": len(sub), "spearman_LLM": sp([r["llm"] for r in sub], [r["obs"] for r in sub]),
                                    "spearman_RUM": sp([r["rum"] for r in sub], [r["obs"] for r in sub]),
                                    "total_LLM": sum(r["llm"] for r in sub), "total_RUM": sum(r["rum"] for r in sub),
                                    "total_actual": sum(r["obs"] for r in sub)}
    res["exposure_vs_actual_spearman"] = sp([r["in_lists"] for r in rows], obs)   # 候選清單抽樣本身與實際人數的相關
    (D / "evaluation.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    (D / "evaluation_courses.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "evaluate"])
    a = ap.parse_args()
    build() if a.cmd == "build" else evaluate()
