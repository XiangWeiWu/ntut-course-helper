"""排課最佳化的實驗：差距拆解與權重敏感度（結果寫入 reports/experiments/）。

gap：同一情境下比較
  E1 各系分開、不限老師授課日（舊做法；合起來會有跨系撞期）
  E2 各系分開、限老師授課日
  E3 全校聯合（限老師授課日、禁止跨系新增撞期）＝ reports/timetable/school_{情境}.json
  每次都記錄 CP-SAT 證明的下界（bound），用來區分「限制造成的代價」與「時限內沒找到最佳解」。
sens：把 W_LOAD、W_MOVE 各乘 0.5／2，看重修衝堂分數、班級負擔、搬動節次怎麼變。

python -m backend.timetable.experiments gap --scenario A --time-limit 20
python -m backend.timetable.experiments sens --depts 工管 資工 電機 機械 化工 --time-limit 20
python -m backend.timetable.experiments global-bound --scenario A --time-limit 300
"""
from __future__ import annotations

import argparse
import json
import time

from backend.config import CURRENT_TERM
from backend.ingest.load import ROOT, load_term

from . import optimize
from .check import evaluate, school_groups, school_new_conflicts

OUT = ROOT / "reports" / "experiments"


def per_dept(sc: str, courses, groups, tl: float, keep_days: bool, depts=None) -> dict:
    base, rooms = sc[0], sc.endswith("R")
    rows, nt, nr = [], {}, {}
    for d, us in groups:
        if depts and d not in depts:
            continue
        r = optimize.solve_units([(d, us)], courses, base, tl, rooms=rooms, keep_days=keep_days)
        if not r["new_time"]:
            rows.append({"dept": d, "status": r["status"]})
            continue
        mov = {u.uid for u in us if u.movable(base)}
        ev = evaluate(us, r["new_time"], mov, r["pairs"], courses, r["new_room"])
        moved = sum(1 for u in us if u.uid in r["new_time"] and
                    {f"{k}-{p}" for k, ps in r["new_time"][u.uid].items() for p in ps} !=
                    {f"{k}-{p}" for k, ps in u.time.items() for p in ps})
        rows.append({"dept": d, "status": r["status"], "model": r["model_objective"], "bound": r["bound"],
                     "checker": ev["objective"], "retake": ev["retake_score"], "load": ev["class_load_excess"],
                     "moved_periods": ev["moved_periods"], "moved_units": moved,
                     "teacher_v": ev["teacher_violations"], "room_v": ev["room_violations"]})
        nt.update(r["new_time"])
        nr.update(r["new_room"])
    units = [u for _, us in groups for u in us]
    ok = [x for x in rows if "model" in x]
    s = lambda k: round(sum(x[k] for x in ok), 2)
    return {"keep_days": keep_days, "time_limit": tl, "rows": rows,
            "sum": {k: s(k) for k in ("model", "bound", "checker", "retake", "load", "moved_periods", "moved_units")},
            "optimal": sum(x["status"] == "OPTIMAL" for x in rows), "depts": len(rows),
            "school_new_conflicts": school_new_conflicts(courses, units, nt, nr) if not depts else None}


def gap(sc: str, tl: float):
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    out = {"scenario": sc}
    for kd in (False, True):
        t0 = time.time()
        out["E2" if kd else "E1"] = r = per_dept(sc, courses, groups, tl, kd)
        r["seconds"] = round(time.time() - t0, 1)
        print(sc, "keep_days" if kd else "no_keep_days", r["sum"], r["optimal"], "/", r["depts"],
              r["school_new_conflicts"] and {k: v for k, v in r["school_new_conflicts"].items() if k != "examples"},
              flush=True)
    p = ROOT / "reports" / "timetable" / f"school_{sc}.json"
    if p.exists():
        out["E3"] = json.loads(p.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"gap_{sc}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def global_bound(sc: str, tl: float):
    """全校模型（不加初始解、不做輪流改善）跑一次，只為取得 CP-SAT 下界。"""
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    t0 = time.time()
    r = optimize.solve_units(groups, courses, sc[0], tl, rooms=sc.endswith("R"))
    res = {"scenario": sc, "time_limit": tl, "status": r["status"], "model": r["model_objective"],
           "bound": r["bound"], "seconds": round(time.time() - t0, 1)}
    print(res, flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"global_bound_{sc}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


def sens(depts: list[str], tl: float, sc: str = "B"):
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    W0 = {"W_LOAD": optimize.W_LOAD, "W_MOVE": optimize.W_MOVE}
    runs = [("基準", {})] + [(f"{k}×{f}", {k: W0[k] * f}) for k in W0 for f in (0.5, 2)]
    out = {"scenario": sc, "depts": depts, "time_limit": tl, "base": W0, "runs": []}
    try:
        for name, w in runs:
            for k, v in W0.items():
                setattr(optimize, k, w.get(k, v))
            r = per_dept(sc, courses, groups, tl, True, set(depts))
            out["runs"].append({"name": name, "weights": {k: getattr(optimize, k) for k in W0},
                                "sum": r["sum"], "rows": r["rows"]})
            print(name, r["sum"], flush=True)
    finally:
        for k, v in W0.items():
            setattr(optimize, k, v)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"sens_{sc}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["gap", "sens", "global-bound"])
    ap.add_argument("--scenario", default="A")
    ap.add_argument("--time-limit", type=float, default=20)
    ap.add_argument("--depts", nargs="*", default=["工管", "資工", "電機", "機械", "化工"])
    a = ap.parse_args()
    if a.cmd == "gap":
        gap(a.scenario, a.time_limit)
    elif a.cmd == "sens":
        sens(a.depts, a.time_limit, a.scenario)
    else:
        global_bound(a.scenario, a.time_limit)


if __name__ == "__main__":
    main()
