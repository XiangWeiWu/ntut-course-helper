"""全校聯合排課最佳化：所有系所放進同一個模型，跨系的教師、教室衝突一起處理。
以各系分開求解的結果（reports/timetable/{系}_{情境}.json）當初始解提示。
接著做「依系所輪流改善」（大鄰域搜尋）：每次只重新最佳化一個系，其他系固定在目前的全校解；
每一步只接受不變差的結果，因此全校可行性（0 新增衝突）一路維持、目標值單調下降。

python -m backend.timetable.run_school [--time-limit 600] [--scenarios A B AR BR] [--hints-dir DIR] [--no-keep-option]
預設加上「重修至少一班可修」保證（keep_option，使用者 2026-11-28 決定）。
輸出：reports/timetable/{系}_{情境}.json（由全校解拆出）、school_{情境}.json、summary.json
"""
from __future__ import annotations

import argparse
import json
import time

from backend.config import CURRENT_TERM
from backend.ingest.load import ROOT, load_term
from backend.sim.engine import clean
import copy

from .check import build_report, evaluate, school_groups, school_new_conflicts
from .optimize import solve_units

OUT = ROOT / "reports" / "timetable"
ZH = {"日": "sun", "一": "mon", "二": "tue", "三": "wed", "四": "thu", "五": "fri", "六": "sat"}


def parse_time_text(t: str) -> dict:
    out = {d: [] for d in ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]}
    for part in (t or "").split():
        if part[0] in ZH:
            out[ZH[part[0]]] += list(part[1:])
    return out


def load_hints(groups, sc, src=None):
    """先前的結果（預設 reports/timetable/{系}_{情境}.json）→ 全校模型的初始解（以課號對應到場次）。"""
    hints, room_hints = {}, {}
    for d, units in groups:
        p = (src or OUT) / f"{d}_{sc}.json"
        if not p.exists():
            continue
        by_ids = {tuple(sorted(u.ids)): u.uid for u in units}
        for m in json.loads(p.read_text(encoding="utf-8")).get("moves", []):
            uid = by_ids.get(tuple(sorted(m["ids"])))
            if not uid:
                continue
            if m.get("time_changed", True):
                hints[uid] = parse_time_text(m["to"])
            if m.get("to_room"):
                room_hints[uid] = m["to_room"]
    return hints, room_hints


def apply_state(courses, units, state_time, state_room, exclude: set[str]):
    """把其他系所目前的建議（時段、教室）套到課程資料的副本上；exclude 內的場次維持原狀。"""
    mod = {c.id: c for c in courses}
    for u in units:
        if u.uid in exclude:
            continue
        for i in u.ids:
            if u.uid in state_time or u.uid in state_room:
                c = copy.copy(mod[i])
                if u.uid in state_time:
                    c.time = state_time[u.uid]
                if u.uid in state_room:
                    c.classrooms = [state_room[u.uid]]
                mod[i] = c
    return list(mod.values())


def improve(sc, r, groups, courses, passes=2, tl=10.0, keep_option=True):
    """依系所輪流改善（大鄰域搜尋）。"""
    base, rooms = sc[0], sc.endswith("R")
    units = [u for _, us in groups for u in us]
    st_t, st_r = dict(r["new_time"]), dict(r["new_room"])
    gain = 0.0
    for p in range(passes):
        for d, us in groups:
            uids = {u.uid for u in us}
            mod = apply_state(courses, units, st_t, st_r, uids)
            cur_t = {k: v for k, v in st_t.items() if k in uids}
            cur_r = {k: v for k, v in st_r.items() if k in uids}
            rr = solve_units([(d, us)], mod, base, tl, rooms=rooms, hints=cur_t, room_hints=cur_r, orig_courses=courses,
                            keep_option=keep_option)
            if not rr["new_time"]:
                continue
            mov = {u.uid for u in us if u.movable(base)}
            prs = [q for q in r["pairs"] if q.u in uids and q.l in uids]
            old = evaluate(us, cur_t, mov, prs, mod, cur_r)["objective"]
            new = evaluate(us, rr["new_time"], mov, prs, mod, rr["new_room"])["objective"]
            if new < old - 1e-6:
                for k in uids:
                    st_t.pop(k, None)
                    st_r.pop(k, None)
                st_t.update(rr["new_time"])
                st_r.update(rr["new_room"])
                gain += old - new
        print(f"  {sc} 第 {p + 1} 輪改善累計 {gain:.2f}", flush=True)
    final = school_new_conflicts(courses, units, st_t, st_r)
    assert final["teacher"] == 0 and final["room"] == 0, f"輪流改善後出現跨系衝突：{final['examples']}"
    return {**r, "new_time": st_t, "new_room": st_r, "status": r["status"] + "+LNS", "lns_gain": round(gain, 2)}


def run(sc: str, time_limit: float, courses, groups, keep_option: bool = True, hints_dir=None) -> dict:
    base, rooms = sc[0], sc.endswith("R")
    hints, room_hints = load_hints(groups, sc, hints_dir)
    t0 = time.time()
    r = solve_units(groups, courses, base, time_limit, rooms=rooms, hints=hints, room_hints=room_hints,
                    keep_option=keep_option)
    model_obj, bound, n_keep = r["model_objective"], r["bound"], r["keep_option_constraints"]
    r = improve(sc, r, groups, courses, keep_option=keep_option)
    units = [u for _, us in groups for u in us]
    conf = school_new_conflicts(courses, units, r["new_time"], r["new_room"])
    reports = {d: build_report(d, us, r, courses, sc) for d, us in groups}
    checker_sum = round(sum(x["checker_objective"] for x in reports.values()), 2)
    head = {"scenario": sc, "status": r["status"], "seconds": round(time.time() - t0, 1),
            "model_objective": model_obj, "lns_gain": r["lns_gain"],
            "objective_after_lns": round(model_obj - r["lns_gain"], 2) if model_obj is not None else None,
            "checker_objective_sum": checker_sum,
            "school_new_conflicts": conf, "hinted_units": len(hints), "bound": bound,
            "keep_option": keep_option, "keep_option_constraints": n_keep,
            "elective_overlaps_new": sum(x["after"]["elective_overlaps_new"] for x in reports.values())}
    for d, rep in reports.items():
        rep["school"] = head
        (OUT / f"{d}_{sc}.json").write_text(json.dumps(clean(rep), ensure_ascii=False), encoding="utf-8")
    (OUT / f"school_{sc}.json").write_text(json.dumps(clean(head), ensure_ascii=False, indent=1), encoding="utf-8")
    print(sc, head, flush=True)
    return reports


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--time-limit", type=float, default=600)
    ap.add_argument("--scenarios", nargs="*", default=["A", "B", "AR", "BR"])
    ap.add_argument("--hints-dir", default=None, help="初始解提示的報告目錄（預設 reports/timetable）")
    ap.add_argument("--no-keep-option", action="store_true", help="不加「重修至少一班可修」保證")
    a = ap.parse_args()
    from pathlib import Path
    hd = Path(a.hints_dir) if a.hints_dir else None
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    all_reps = {}
    for sc in a.scenarios:
        all_reps[sc] = run(sc, a.time_limit, courses, groups, not a.no_keep_option, hd)
    summary = []
    for d, _ in groups:
        row = {"dept": d}
        for sc, reps in all_reps.items():
            r = reps[d]
            row[sc] = {"status": r["status"], "retake_before": r["before"]["retake_score"], "retake_after": r["after"]["retake_score"],
                       "pairs_before": r["before"]["retake_pairs"], "pairs_after": r["after"]["retake_pairs"],
                       "moves": len(r["moves"]), "model": None, "checker": r["checker_objective"],
                       "new_conflicts": r["after"]["teacher_violations"] + r["after"]["room_violations"] + r["after"]["class_required_conflicts"],
                       "missing": sum(len(c.get("missing", [])) for c in r["cohorts"]),
                       "load_before": r["before"]["class_load_excess"], "load_after": r["after"]["class_load_excess"],
                       "room_changes": r["after"].get("room_changes", 0),
                       "elective_overlaps_new": r["after"].get("elective_overlaps_new", 0),
                       "room_rule_violations": len(r["after"].get("room_rule_violations", []))}
        summary.append(row)
    (OUT / "summary.json").write_text(json.dumps(clean(summary), ensure_ascii=False, indent=1), encoding="utf-8")
    from .verify_reports import verify                    # 發布前獨立複驗（並修正各系違規數的比對基準）
    for sc in a.scenarios:
        print(verify(sc, courses, groups, write=True), flush=True)


if __name__ == "__main__":
    main()
