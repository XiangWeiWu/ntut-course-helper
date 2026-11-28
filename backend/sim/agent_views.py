"""把代理人模擬的結果整理成網站「代理人模擬」分頁要顯示的資料（API 與靜態匯出共用）。

timetable_view()：階段一（各排課方案 × 5 seeds）的總表、各系／各班重修選上率、逐人追蹤、樣本數與抽樣誤差。
llm_view()：Haiku／Sonnet／隨機效用模型的志願序試驗：逐位學生的背景、候選課、各模型排序與理由、評分與信賴區間。
"""
from __future__ import annotations

import json

import numpy as np

from backend.ingest.load import ROOT

SIM = ROOT / "reports" / "sim_timetable"
LLM = ROOT / "reports" / "sim_llm"
SCEN = ["現況", "A", "B", "AR", "BR"]
METRICS = ["retake_feasible_rate", "retake_success_rate", "retake_success_given_feasible", "retake_students_all_ok",
           "required_early_periods_mean", "required_evening_periods_mean", "required_p9_periods_mean",
           "elective_credits_mean", "days_on_campus_mean"]


def timetable_view(name="eval_remaining_p0.05.json") -> dict | None:
    p = SIM / name
    if not p.exists():
        return None
    r = json.loads(p.read_text(encoding="utf-8"))
    S, runs = r["summary"], r["runs"]
    seeds = len(r["seeds"])
    out = {"seeds": seeds, "base_p": r["base_p"], "capacity": r["capacity"],
           "students": runs[SCEN[0]][0]["students"],
           "retake_students": float(np.mean([x["retake_students"] for x in runs[SCEN[0]]])),
           "retake_needs": float(np.mean([x["retake_needs"] for x in runs[SCEN[0]]])),
           "scenarios": {}, "by_dept": {}, "by_class": {}, "traces": []}
    for sc in SCEN:
        row = {k: S[sc][k] for k in METRICS}
        for k in METRICS:                              # 跨 seed 的標準誤
            v = np.array([x[k] for x in runs[sc]])
            row[k] = {**row[k], "se": float(v.std(ddof=1) / np.sqrt(len(v))) if len(v) > 1 else None}
        if "paired_diff_vs_now" in S[sc]:
            row["diff"] = {k: S[sc]["paired_diff_vs_now"][k] for k in METRICS}
        out["scenarios"][sc] = row
        out["by_dept"][sc] = S[sc]["retake_by_dept"]
        out["by_class"][sc] = S[sc]["retake_by_class"]
    # 逐人追蹤：第一個 seed 的取樣學生，同一位學生在各方案下的結果（共同隨機數 → 同一批人、同樣的重修需求）
    tr = {sc: {(t["sid"], t["course"]): t for t in runs[sc][0].get("traces", [])} for sc in SCEN}
    for key, t0 in tr[SCEN[0]].items():
        out["traces"].append({"sid": t0["sid"], "class": t0["class"], "course": t0["course"], "sections": t0["sections"],
                              "by_scenario": {sc: {k: tr[sc][key][k] for k in ("result", "got", "free_sections", "free_full")}
                                              for sc in SCEN if key in tr[sc]}})
    return out


def _jac(a, b, k=5):
    A, B = set(a[:k]), set(b[:k])
    return len(A & B) / len(A | B) if A | B else 1.0


def _boot(v, n=5000, seed=0):
    v = np.asarray(v, float)
    rng = np.random.default_rng(seed)
    bs = [v[rng.integers(0, len(v), len(v))].mean() for _ in range(n)]
    return {"mean": float(v.mean()), "ci95": [float(x) for x in np.percentile(bs, [2.5, 97.5])]}


def llm_view() -> dict | None:
    f = LLM / "pilot_input_full.json"
    if not f.exists():
        return None
    full = json.loads(f.read_text(encoding="utf-8"))
    models, reasons = {}, {}
    for m in ("haiku", "haiku_2", "sonnet", "sonnet_2"):
        p = LLM / f"pilot_{m}.json"
        if p.exists():
            rows = json.loads(p.read_text(encoding="utf-8"))
            models[m] = {int(x["sid"]): [str(i) for i in x["ranking"]] for x in rows}
            reasons[m] = {int(x["sid"]): x.get("reason", "") for x in rows}
    sids = [p["sid"] for p in full]
    J = lambda a, b: [_jac(models[a].get(s, []), models[b].get(s, [])) for s in sids]
    agree = {}
    if {"haiku", "haiku_2", "sonnet", "sonnet_2"} <= set(models):
        cross = np.mean([J("haiku", "sonnet"), J("haiku", "sonnet_2"), J("haiku_2", "sonnet"), J("haiku_2", "sonnet_2")], axis=0)
        agree = {"Haiku 兩次": _boot(J("haiku", "haiku_2")), "Sonnet 兩次": _boot(J("sonnet", "sonnet_2")),
                 "Haiku vs Sonnet（4 組平均）": _boot(cross),
                 "Sonnet 兩次 − 跨模型": _boot(np.array(J("sonnet", "sonnet_2")) - cross)}
        d = np.array(J("sonnet", "sonnet_2")) - cross
        agree["n_for_0.05"] = int(np.ceil(((1.96 + 0.84) * d.std(ddof=1) / 0.05) ** 2))
    scores = json.loads((LLM / "pilot_scores.json").read_text(encoding="utf-8")) if (LLM / "pilot_scores.json").exists() else {}
    students = []
    for p in full:
        s = p["sid"]
        students.append({"sid": s, "profile": p["profile"], "candidates": p["candidates"], "people": p["people"],
                         "ranks": {"RUM": p["rum_rank"][:8], **{m: models[m].get(s, []) for m in models}},
                         "reasons": {m: reasons[m].get(s, "") for m in reasons}})
    pop = ROOT / "reports" / "sim_llm_pop" / "evaluation.json"
    population = json.loads(pop.read_text(encoding="utf-8")) if pop.exists() else None
    tp = ROOT / "reports" / "sim_timetable" / "time_pref.json"
    time_pref = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else None
    return {"students": students, "scores": scores.get("scores", []), "agreement": agree,
            "population": population, "time_pref": time_pref}
