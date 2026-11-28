"""由歷年資料估計學生的時段偏好（自然實驗：同一門課、同一位老師換了時段，修課人數怎麼變）。

設計（雙向固定效果）：
  log(修課人數+1)_{c,t} = μ_c + τ_t + β_早·第1節節數 + β_9·第9節節數 + β_晚·晚間A–D節數 + β_五·星期五節數 + ε
- c＝課程代碼＋教師（跨學期辨識「同一門課」）；μ_c 吸收課程本身的熱門程度與老師的口碑，
  τ_t 吸收學期整體的人數變化 → β 只由「同一門課換時段」的變化識別。
- 只用選修與通識（學生自己選；必修是預排的，時段不影響人數）、大學部或通識課、該學期只開一班的課。
- 已達備註上限的課（人數被名額截斷）另外排除做穩健性檢查。
- 標準誤以課程（c）為群集（cluster-robust）。

對應到模擬的效用：logit 模型中 log(選課人數) 的變化 ≈ 效用變化（份額很小時），因此
  每節第 1 節的效用 = −Betas.early × 平均早課厭惡(0.8) / 2  ⇒  Betas.early ≈ −β_早 / 0.4
  每節晚間的效用   = −Betas.evening × 平均晚課厭惡(1.2) / 2 ⇒  Betas.evening ≈ −β_晚 / 0.6
限制：時段改變可能不是隨機的（例如因為人少才換），名額截斷會讓 β 偏向 0。

python -m backend.sim.time_pref
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict

import numpy as np

from backend.config import CURRENT_TERM
from backend.domain.courses import from_raw
from backend.domain.timeslots import slots_of
from backend.ingest.load import ROOT, _prev_terms, _raw_courses, parse_home_class
from .utility import is_general

OUT = ROOT / "reports" / "sim_timetable" / "time_pref.json"
FEATS = ["早八（第1節）", "第9節", "晚間A–D", "星期五"]


def panel(terms=11, drop_censored=False):
    rows = []
    for y, s in [CURRENT_TERM] + _prev_terms(*CURRENT_TERM, terms - 1):
        try:
            raw = _raw_courses(y, s)
        except FileNotFoundError:
            continue
        cs = [from_raw(x) for x in raw]
        keys = Counter(f"{c.code}|{'/'.join(sorted(c.teachers))}" for c in cs)
        for c in cs:
            if c.required and not is_general(c):
                continue
            if not c.mask or c.people <= 0 or not c.code:
                continue
            if not (is_general(c) or any(parse_home_class(n) for n in c.classes)):
                continue
            k = f"{c.code}|{'/'.join(sorted(c.teachers))}"
            if keys[k] > 1:
                continue
            if drop_censored and c.notes_limit and c.people >= c.notes_limit:
                continue
            sl = slots_of(c.mask)
            x = [sum(p == "1" for _, p in sl), sum(p == "9" for _, p in sl), sum(p in "ABCD" for _, p in sl),
                 sum(d == "fri" for d, _ in sl)]
            rows.append((k, f"{y}-{s}", np.log1p(c.people), x))
    return rows


def twoway_fe(rows, iters=200):
    keys = [r[0] for r in rows]
    cnt = Counter(keys)
    rows = [r for r in rows if cnt[r[0]] >= 2]                # 只出現一學期的課沒有組內變異
    k_idx = {k: i for i, k in enumerate(sorted({r[0] for r in rows}))}
    t_idx = {t: i for i, t in enumerate(sorted({r[1] for r in rows}))}
    K = np.array([k_idx[r[0]] for r in rows])
    T = np.array([t_idx[r[1]] for r in rows])
    Y = np.array([r[2] for r in rows])
    X = np.array([r[3] for r in rows], float)
    M = np.column_stack([Y, X])
    gmean = lambda G, A: np.column_stack([np.bincount(G, A[:, j])[G] / np.bincount(G)[G] for j in range(A.shape[1])])
    for _ in range(iters):                                     # 交替去除課程與學期平均（雙向固定效果）
        M = M - gmean(K, M)
        M = M - gmean(T, M)
    y, x = M[:, 0], M[:, 1:]
    keep = x.std(axis=0) > 0
    x = x[:, keep]
    XtX_inv = np.linalg.inv(x.T @ x)
    b = XtX_inv @ x.T @ y
    e = y - x @ b
    meat = np.zeros((x.shape[1], x.shape[1]))                  # cluster-robust（以課程為群集）
    for g in range(len(k_idx)):
        idx = K == g
        if idx.any():
            sg = x[idx].T @ e[idx]
            meat += np.outer(sg, sg)
    G, n, p = len(k_idx), len(y), x.shape[1] + len(k_idx) + len(t_idx)
    V = XtX_inv @ meat @ XtX_inv * G / (G - 1) * (n - 1) / max(n - p, 1)
    se = np.sqrt(np.diag(V))
    names = [f for f, k in zip(FEATS, keep) if k]
    var = {f: int((np.array([r[3][i] for r in rows]) > 0).sum()) for i, f in enumerate(FEATS)}
    changed = defaultdict(set)
    for r in rows:
        changed[r[0]].add(tuple(r[3]))
    return {"n_obs": n, "n_courses": G, "n_terms": len(t_idx),
            "courses_with_time_change": sum(len(v) > 1 for v in changed.values()),
            "obs_with_feature": var,
            "coef": {f: {"beta": float(bi), "se": float(si), "pct_per_period": float(np.expm1(bi) * 100)}
                     for f, bi, si in zip(names, b, se)}}


def estimate() -> dict:
    out = {"main": twoway_fe(panel()), "drop_censored": twoway_fe(panel(drop_censored=True))}
    b = out["main"]["coef"]
    out["implied_betas"] = {
        "early": max(0.0, -b["早八（第1節）"]["beta"] / 0.4) if "早八（第1節）" in b else None,
        "evening": max(0.0, -b["晚間A–D"]["beta"] / 0.6) if "晚間A–D" in b else None,
        "note": "效用尺度：模擬中平均早課厭惡 0.8、晚課厭惡 1.2，每節效用 = −Betas × 厭惡 / 2；負的估計值（人數反而增加）截為 0",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


if __name__ == "__main__":
    print(json.dumps(estimate(), ensure_ascii=False, indent=1))
