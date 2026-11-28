"""LLM 代理人試驗的評分（reports/sim_llm/）：同一批 38 位學生、同樣的候選課，比較 Haiku、Sonnet 與隨機效用模型（RUM）。

指標（每項都可由資料直接檢查，不依賴模型自述）：
- 有效性：只用候選課 id、沒有空清單、學分是否大致符合預算。
- 對偏好的反應：選到的課在第 1 節／晚上的節數 − 候選課平均，與學生的厭惡程度做 Spearman 相關（應為負）；
  排斥英語授課的學生選英語課的比例 vs 候選課中的比例。
- 位置偏誤：前 5 志願中的本系課，在「本系組」內的平均相對位置（組內順序隨機 → 無偏誤時約 0.5；越小越偏好排在前面的課）。
- 一致度：前 5 志願的 Jaccard（Haiku vs Sonnet、各自 vs RUM）。
- 與實際人數：前 5 志願的平均 log(修課人數) − 候選課平均（正＝傾向選熱門課；RUM 的 α 由人數校準，應為正）。

python -m backend.sim.llm_pilot_eval
"""
from __future__ import annotations

import json
import math

import numpy as np

from backend.ingest.load import ROOT

D = ROOT / "reports" / "sim_llm"


def spearman(a, b, n_perm=2000):
    """Spearman 相關與雙尾置換檢定 p 值（不依賴 scipy）。"""
    import pandas as pd
    ra, rb = pd.Series(a).rank().values, pd.Series(b).rank().values
    if len(ra) < 3 or ra.std() == 0 or rb.std() == 0:
        return float("nan"), float("nan")
    r = float(np.corrcoef(ra, rb)[0, 1])
    rng = np.random.default_rng(0)
    perm = [np.corrcoef(ra, rng.permutation(rb))[0, 1] for _ in range(n_perm)]
    return round(r, 3), round(float(np.mean(np.abs(perm) >= abs(r) - 1e-12)), 4)


def score(full, ranks: dict[int, list[str]], name: str) -> dict:
    inv = empty = 0
    d_early, d_even, av_e, av_v = [], [], [], []
    eng_chosen, eng_base, pos, pop, credit_ratio, n_chosen = [], [], [], [], [], []
    for p in full:
        cand = {c["id"]: c for c in p["candidates"]}
        order = [c["id"] for c in p["candidates"]]
        r = ranks.get(p["sid"], [])
        bad = [x for x in r if x not in cand]
        inv += len(bad)
        r = [x for x in r if x in cand]
        if not r:
            empty += 1
            continue
        n_chosen.append(len(r))
        top = r[:5]
        early = lambda i: sum(ch == "1" for ch in cand[i]["時間"])
        even = lambda i: sum(ch in "ABCD" for ch in cand[i]["時間"])
        d_early.append(np.mean([early(i) for i in top]) - np.mean([early(i) for i in order]))
        d_even.append(np.mean([even(i) for i in top]) - np.mean([even(i) for i in order]))
        av_e.append(p["aversion"]["early"])
        av_v.append(p["aversion"]["evening"])
        if p["profile"]["英語授課"] == "排斥":
            eng_chosen.append(np.mean([cand[i]["英語授課"] for i in top]))
            eng_base.append(np.mean([c["英語授課"] for c in p["candidates"]]))
        own = [c["id"] for c in p["candidates"] if c["開課"] == p["profile"]["系"]]   # 本系組內順序為隨機
        ch = [i for i in top if i in own]
        if len(own) > 1 and ch:
            pos.append(np.mean([own.index(i) / (len(own) - 1) for i in ch]))
        lp = lambda i: math.log1p(p["people"][i])
        pop.append(np.mean([lp(i) for i in top]) - np.mean([lp(i) for i in order]))
        budget = p["profile"]["選修學分預算"]
        if budget > 0:
            credit_ratio.append(sum(cand[i]["學分"] for i in r) / budget)
    return {
        "model": name, "students": len(full), "empty": empty, "invalid_ids": inv,
        "n_chosen_mean": float(np.mean(n_chosen)) if n_chosen else 0,
        "listed_credits_over_budget_median": float(np.median(credit_ratio)) if credit_ratio else None,
        "early_response_spearman": spearman(av_e, d_early), "evening_response_spearman": spearman(av_v, d_even),
        "english_averse_chosen_vs_base": [float(np.mean(eng_chosen)), float(np.mean(eng_base))] if eng_chosen else None,
        "own_block_position_top5": float(np.mean(pos)), "popularity_tilt_top5": float(np.mean(pop)),
    }


def rum_noisy(full, draws=2) -> dict:
    """RUM 加上 Gumbel 雜訊的兩次抽樣（模擬中實際使用的版本），作為「同一模型重抽一次」一致度的參考。"""
    from backend.config import CURRENT_TERM
    from backend.ingest.load import load_term
    from .calibrate import load_alpha
    from .population import generate
    from .utility import Betas, elective_pool
    cs = list(load_term(*CURRENT_TERM))
    st = {s.sid: s for s in generate(cs, np.random.default_rng(0), 1.0)}      # 與試驗輸入相同的母體
    pool, b = elective_pool(cs, load_alpha(*CURRENT_TERM)), Betas()
    rng = np.random.default_rng(11)
    out = {}
    for k in range(draws):
        out[f"RUM_noise_{k + 1}"] = r = {}
        for p in full:
            v = pool.systematic(st[p["sid"]], b)
            ids = [c["id"] for c in p["candidates"]]
            u = [v[pool.index[i]] + b.noise * rng.gumbel() for i in ids]
            r[p["sid"]] = [ids[j] for j in np.argsort(u)[::-1] if u[j] > b.outside][:8]
    return out


def jaccard(a, b, k=5):
    A, B = set(a[:k]), set(b[:k])
    return len(A & B) / len(A | B) if A | B else 1.0


def main():
    full = json.loads((D / "pilot_input_full.json").read_text(encoding="utf-8"))
    models = {"RUM": {p["sid"]: p["rum_rank"][:8] for p in full}}
    models.update(rum_noisy(full))
    for m in ("haiku", "sonnet", "haiku_2", "sonnet_2"):
        f = D / f"pilot_{m}.json"
        if f.exists():
            models[m] = {int(x["sid"]): [str(i) for i in x["ranking"]] for x in json.loads(f.read_text(encoding="utf-8"))}
    res = {"scores": [score(full, r, m) for m, r in models.items()], "agreement_top5_jaccard": {}}
    names = list(models)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            res["agreement_top5_jaccard"][f"{a}-{b}"] = float(np.mean(
                [jaccard(models[a].get(p["sid"], []), models[b].get(p["sid"], [])) for p in full]))
    (D / "pilot_scores.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
