"""排課最佳化的實驗：差距拆解與權重敏感度（結果寫入 reports/experiments/）。

gap：同一情境下比較
  E1 各系分開、不限老師授課日（舊做法；合起來會有跨系撞期）
  E2 各系分開、限老師授課日
  E3 全校聯合（限老師授課日、禁止跨系新增撞期）＝ reports/timetable/school_{情境}.json
  每次都記錄 CP-SAT 證明的下界（bound），用來區分「限制造成的代價」與「時限內沒找到最佳解」。
sens：把 W_LOAD、W_MOVE 各乘 0.5／2，看重修衝堂分數、班級負擔、搬動節次怎麼變。
equity：從學生角度檢查（不重跑最佳化，只讀 reports/timetable 的各系報告）：每個 2 年級以上的班 × 同系低年級必修，
  該班學生重修時「全校同名課中不與本班必修衝堂」的班數，現況 vs 各方案；特別列出「原本有班可修、方案後 0 班」的組合。
  目標函數是「逐對衝堂 × 權重 ÷ 他班時段數」的總和（功利式代理指標），不保證每一組都至少留一班（最壞情況）。

python -m backend.timetable.experiments gap --scenario A --time-limit 20
python -m backend.timetable.experiments sens --depts 工管 資工 電機 機械 化工 --time-limit 20
python -m backend.timetable.experiments global-bound --scenario A --time-limit 300
python -m backend.timetable.experiments equity
python -m backend.timetable.experiments keep-option --scenario A --time-limit 300
python -m backend.timetable.experiments ee --scenario B --time-limit 30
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
                     "teacher_v": ev["teacher_violations"], "room_v": ev["room_violations"],
                     "ee": ev["elective_overlaps_new"], "ee_cap_v": ev["elective_cap_violations"],
                     "edge": ev["required_edge_periods"]})
        nt.update(r["new_time"])
        nr.update(r["new_room"])
    units = [u for _, us in groups for u in us]
    ok = [x for x in rows if "model" in x]
    s = lambda k: round(sum(x[k] for x in ok), 2)
    return {"keep_days": keep_days, "time_limit": tl, "rows": rows,
            "sum": {k: s(k) for k in ("model", "bound", "checker", "retake", "load", "moved_periods", "moved_units", "ee", "ee_cap_v", "edge")},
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


def ee_calib(depts: list[str], tl: float, sc: str = "B"):
    """同班選修×選修新增重疊的權重校準：W_EE × CAP_EE 的組合，看重修衝堂分數與新增選修互撞組數的取捨。"""
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    W0 = (optimize.W_EE, optimize.CAP_EE)
    runs = [(w, 0) for w in (1.0,)] + [(w, 1) for w in (0.1, 0.25, 0.5, 1.0, 2.0)] + [(0.5, 2), (0.5, 99)]
    out = {"scenario": sc, "depts": depts, "time_limit": tl, "runs": []}
    try:
        for w, cap in runs:
            optimize.W_EE, optimize.CAP_EE = w, cap
            r = per_dept(sc, courses, groups, tl, True, set(depts))
            out["runs"].append({"W_EE": w, "CAP_EE": cap, "sum": r["sum"], "rows": r["rows"]})
            print(w, cap, r["sum"], flush=True)
    finally:
        optimize.W_EE, optimize.CAP_EE = W0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"ee_calib_{sc}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def edge_calib(depts: list[str], tl: float, sc: str = "B"):
    """必修排在第 1／9 節的扣分校準：看重修衝堂分數與「必修在第 1／9 節的節數」的取捨。"""
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    W0, H0 = optimize.W_EDGE, optimize.EDGE_HARD
    out = {"scenario": sc, "depts": depts, "time_limit": tl, "runs": []}
    p = OUT / f"edge_calib_{sc}.json"
    if p.exists():                                  # 接續先前的結果
        out["runs"] = json.loads(p.read_text(encoding="utf-8"))["runs"]
    done = {(x["W_EDGE"], x.get("hard", False)) for x in out["runs"]}
    try:
        for w, hard in [(w, False) for w in (0.0, 0.1, 0.25, 0.5, 1.0, 2.0)] + [(0.0, True), (0.5, True)]:
            if (w, hard) in done:
                continue
            optimize.W_EDGE, optimize.EDGE_HARD = w, hard
            r = per_dept(sc, courses, groups, tl, True, set(depts))
            out["runs"].append({"W_EDGE": w, "hard": hard, "sum": r["sum"], "rows": r["rows"]})
            print(w, hard, r["sum"], flush=True)
    finally:
        optimize.W_EDGE, optimize.EDGE_HARD = W0, H0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"edge_calib_{sc}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def equity(scenarios=("A", "B", "AR", "BR"), report_dir=None, write=True):
    from .run_school import parse_time_text
    report_dir = report_dir or ROOT / "reports" / "timetable"
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    sl = lambda t: {(d, p) for d, ps in t.items() for p in ps}
    combos = optimize.option_combos(courses)       # 與 keep_option 限制使用同一個定義

    def free(tm):
        out = []
        for _, own, _, secs in combos:
            req = set().union(*[sl(tm[i]) for i in own])
            out.append(sum(not (sl(tm[i]) & req) for i in secs))
        return out

    base_tm = {c.id: c.time for c in courses}
    base = free(base_tm)
    res = {"combos": len(combos), "zero_now": sum(x == 0 for x in base), "scenarios": {}}
    for sc in scenarios:
        tm = dict(base_tm)
        for d, _ in groups:
            p = report_dir / f"{d}_{sc}.json"
            if p.exists():
                for m in json.loads(p.read_text(encoding="utf-8"))["moves"]:
                    if m.get("time_changed", True):
                        for i in m["ids"]:
                            tm[i] = parse_time_text(m["to"])
        f = free(tm)
        res["scenarios"][sc] = {
            "more": sum(b > a for a, b in zip(base, f)), "fewer": sum(b < a for a, b in zip(base, f)),
            "zero_after": sum(x == 0 for x in f), "zero_resolved": sum(a == 0 < b for a, b in zip(base, f)),
            "zero_new": [{"class": combos[k][0], "course": combos[k][2], "before": base[k]}
                         for k in range(len(f)) if f[k] == 0 < base[k]]}
        r = res["scenarios"][sc]
        print(sc, {k: (len(v) if isinstance(v, list) else v) for k, v in r.items()}, flush=True)
    if write:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "equity.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def keep_option_run(sc: str, tl: float):
    """加上 keep_option（最壞情況保證）重跑全校流程，結果寫到 reports/experiments/keep_option_{時限秒數}/，不覆蓋網站資料。"""
    from backend.sim.engine import clean
    from .check import build_report
    from .run_school import improve, load_hints
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    base, rooms = sc[0], sc.endswith("R")
    hints, room_hints = load_hints(groups, sc)
    t0 = time.time()
    r = optimize.solve_units(groups, courses, base, tl, rooms=rooms, hints=hints, room_hints=room_hints, keep_option=True)
    print(sc, "global", r["status"], r["model_objective"], r["bound"], "限制組合", r["keep_option_constraints"], flush=True)
    model_obj = r["model_objective"]
    r = improve(sc, r, groups, courses, keep_option=True)
    units = [u for _, us in groups for u in us]
    conf = school_new_conflicts(courses, units, r["new_time"], r["new_room"])
    d_out = OUT / f"keep_option_{int(tl)}"
    d_out.mkdir(parents=True, exist_ok=True)
    reports = {d: build_report(d, us, r, courses, sc) for d, us in groups}
    for d, rep in reports.items():
        (d_out / f"{d}_{sc}.json").write_text(json.dumps(clean(rep), ensure_ascii=False), encoding="utf-8")
    head = {"scenario": sc, "time_limit": tl, "status": r["status"], "seconds": round(time.time() - t0, 1),
            "model_objective": model_obj, "lns_gain": r["lns_gain"], "bound": r["bound"],
            "keep_option_constraints": r["keep_option_constraints"],
            "checker_objective_sum": round(sum(x["checker_objective"] for x in reports.values()), 2),
            "retake_after": round(sum(x["after"]["retake_score"] for x in reports.values()), 2),
            "school_new_conflicts": {k: v for k, v in conf.items() if k != "examples"}}
    head["equity"] = equity((sc,), d_out, write=False)["scenarios"][sc]
    (d_out / f"school_{sc}.json").write_text(json.dumps(clean(head), ensure_ascii=False, indent=1), encoding="utf-8")
    print(head, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["gap", "sens", "global-bound", "equity", "keep-option", "ee", "edge"])
    ap.add_argument("--scenario", default="A")
    ap.add_argument("--time-limit", type=float, default=20)
    ap.add_argument("--depts", nargs="*", default=["工管", "資工", "電機", "機械", "化工"])
    a = ap.parse_args()
    if a.cmd == "gap":
        gap(a.scenario, a.time_limit)
    elif a.cmd == "equity":
        equity()
    elif a.cmd == "keep-option":
        keep_option_run(a.scenario, a.time_limit)
    elif a.cmd == "edge":
        edge_calib(a.depts, a.time_limit, a.scenario)
    elif a.cmd == "ee":
        ee_calib(a.depts, a.time_limit, a.scenario)
    elif a.cmd == "sens":
        sens(a.depts, a.time_limit, a.scenario)
    else:
        global_bound(a.scenario, a.time_limit)


if __name__ == "__main__":
    main()
