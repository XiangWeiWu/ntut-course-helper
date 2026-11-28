"""發布前的獨立複驗：只讀 reports/timetable/{系}_{情境}.json（網站實際顯示的內容），
重建全校新課表，再跑一次全校教師／教室撞期檢查，不使用最佳化模型的任何輸出物件。

同時：
- 檢查同一課號在不同系報告中的建議是否一致（合開課必須一起搬）；
- 為搬動清單補上 classes（合開班級）與 people（本學期修課人數；選修＜13 人＝《選課辦法》第五條
  大學部選修最低開課人數，專任教師可放寬為 10 人；搬動後若流失學生可能停開，介面會提醒）；
- 修正 school.school_new_conflicts（moved_courses＝實際改變的課號數）；
- 重算各系 after 的「新增教師／教室／同班衝堂」：比對對象改為「已套用他系建議」的全校課表。
  （build_report 以原始課表當他系位置；全校解中他系的課可能已搬走、空出時段，
   本系的課搬進去會被誤判為撞期——A 方案 29 組全是這種情形，套用後為 0。）

python -m backend.timetable.verify_reports [--scenarios A B AR BR] [--write]
"""
from __future__ import annotations

import argparse
import json

from backend.config import CURRENT_TERM
from backend.ingest.load import load_term

from .check import evaluate, school_groups, school_new_conflicts
from .run_school import OUT, apply_state, parse_time_text


def verify(sc: str, courses, groups, write: bool = False) -> dict:
    units = [u for _, us in groups for u in us]
    people = {c.id: c.people for c in courses}
    by_ids = {tuple(sorted(u.ids)): u for u in units}
    new_time, new_room, seen, mismatch, unknown = {}, {}, {}, [], 0
    reps = {}
    for d, _ in groups:
        p = OUT / f"{d}_{sc}.json"
        if not p.exists():
            continue
        rep = json.loads(p.read_text(encoding="utf-8"))
        reps[d] = (p, rep)
        for m in rep.get("moves", []):
            k = tuple(sorted(m["ids"]))
            u = by_ids.get(k)
            if u is None:
                unknown += 1
                continue
            m["classes"] = u.classes
            m["people"] = sum(people.get(i, 0) for i in u.ids)
            sig = (m["to"], m.get("to_room"))
            if k in seen and seen[k] != sig:
                mismatch.append((k, seen[k], sig))
            seen[k] = sig
            if m.get("time_changed", True):
                new_time[u.uid] = parse_time_text(m["to"])
            if m.get("to_room"):
                new_room[u.uid] = m["to_room"]
    conf = school_new_conflicts(courses, units, new_time, new_room)
    out = {"scenario": sc, "reports": len(reps), "moved_units": len(seen), "unknown_moves": unknown,
           "cross_dept_mismatch": len(mismatch), "school_new_conflicts": conf}
    base = sc[0]
    dept_viol, ee = {}, {}
    for d, us in groups:
        if d not in reps:
            continue
        uids = {u.uid for u in us}
        mod = apply_state(courses, units, new_time, new_room, uids)
        ev = evaluate(us, {k: v for k, v in new_time.items() if k in uids}, {u.uid for u in us if u.movable(base)},
                      [], mod, {k: v for k, v in new_room.items() if k in uids})
        dept_viol[d] = {k: ev[k] for k in ("teacher_violations", "room_violations", "class_required_conflicts")}
        ee[d] = (ev["elective_overlaps_new"], ev["elective_cap_violations"])
    out["dept_new_conflicts"] = sum(sum(v.values()) for v in dept_viol.values())
    out["elective_overlaps_new"] = sum(a for a, _ in ee.values())         # 同班選修×選修：允許少量（每班上限）
    out["elective_cap_violations"] = sum(b for _, b in ee.values())
    if write:
        for d, (p, rep) in reps.items():
            if "school" in rep:
                rep["school"]["school_new_conflicts"] = conf
            rep["after"].update(dept_viol[d])
            rep["after"]["violations_basis"] = "已套用他系建議的全校課表"
            p.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
        sp = OUT / f"school_{sc}.json"
        if sp.exists():
            head = json.loads(sp.read_text(encoding="utf-8"))
            head["school_new_conflicts"] = conf
            sp.write_text(json.dumps(head, ensure_ascii=False, indent=1), encoding="utf-8")
        smp = OUT / "summary.json"
        if smp.exists():
            summ = json.loads(smp.read_text(encoding="utf-8"))
            for row in summ:
                if sc in row and row["dept"] in dept_viol:
                    row[sc]["new_conflicts"] = sum(dept_viol[row["dept"]].values())
            smp.write_text(json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", nargs="*", default=["A", "B", "AR", "BR"])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    courses = list(load_term(*CURRENT_TERM))
    groups = school_groups(courses)
    bad = False
    for sc in a.scenarios:
        r = verify(sc, courses, groups, a.write)
        print(r, flush=True)
        c = r["school_new_conflicts"]
        bad |= bool(c["teacher"] or c["room"] or r["cross_dept_mismatch"] or r["unknown_moves"] or r["dept_new_conflicts"] or r["elective_cap_violations"])
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
