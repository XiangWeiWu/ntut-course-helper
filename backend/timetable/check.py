"""獨立檢查器＋每屆畢業檢查＋報告輸出。

evaluate() 不使用最佳化模型的任何變數或線性化，只用「課表 → 時段集合」直接逐項計算，
用來交叉驗證 CP-SAT 回報的目標值，以及確認沒有「新增」教師/教室撞期或同班必修衝堂。
"""
from __future__ import annotations

import gzip
import json
from collections import defaultdict
from functools import lru_cache

from backend.config import CURRENT_TERM
from backend.domain.courses import REQUIRED_TYPES, Course
from backend.ingest.load import RAW, SNAPSHOT, parse_home_class
from .data import DAY5, DAYSEQ, Unit, slots
from backend.domain.load import load_excess
from . import optimize as _opt
from .optimize import CLASS_BALANCE, W_LOAD, W_MOVE, W_P1, W_ROOM_CHANGE, solve_dept

DAY_ZH = {"sun": "日", "mon": "一", "tue": "二", "wed": "三", "thu": "四", "fri": "五", "sat": "六"}


def time_text(t: dict) -> str:
    return " ".join(f"{DAY_ZH[d]}{''.join(ps)}" for d, ps in t.items() if ps) or "—"


def evaluate(units: list[Unit], times: dict[str, dict], movable: set[str], pairs, courses: list[Course],
             rooms_new: dict[str, str] | None = None) -> dict:
    """新增衝突＝不可同時上課（共用教師／開給同一班）的兩門課，在「原本沒有重疊的節次」上重疊；
    教室：兩個場次「現在在同一間教室」且在「原本不是同教室同節次」的節次重疊。
    逐一比對每個被搬的場次與全校其他所有課（含本系其他場次），不使用模型的任何結構。
    rooms_new：換了教室的場次 → 新教室；另外依 rooms.py 的規則獨立檢查每次換教室是否合規。"""
    RN = rooms_new or {}
    S = {u.uid: slots(times.get(u.uid, u.time)) for u in units}
    O = {u.uid: slots(u.time) for u in units}
    U = {u.uid: u for u in units}
    in_units = {i for u in units for i in u.ids}
    r0 = {u.uid: (u.room_keys[0] if u.room_keys else None) for u in units}
    r1 = {u.uid: RN.get(u.uid, r0[u.uid]) for u in units}
    occupants = [(f"u{u.uid}", set(u.teachers), r0[u.uid], r1[u.uid], set(u.classes), u.required, O[u.uid], S[u.uid])
                 for u in units]
    for c in courses:
        if c.mask and c.id not in in_units:
            rr = c.classrooms[0] if len(c.classrooms) == 1 else None
            occupants.append((f"c{c.id}", set(c.teachers), rr, rr, set(), False, slots(c.time), slots(c.time)))
    new = {"teacher": 0, "room": 0, "class": 0, "elective": 0}
    ee_class: dict[str, int] = defaultdict(int)
    seen = set()
    for uid in movable:
        u = U[uid]
        for key, ts, ro, rn, cl, req, orig, now in occupants:
            if key == f"u{uid}" or frozenset((key, f"u{uid}")) in seen:
                continue
            seen.add(frozenset((key, f"u{uid}")))
            if (S[uid] & now) - (O[uid] & orig):          # 只有原本就重疊的節次 → 不算新增
                new["teacher"] += bool(set(u.teachers) & ts)
                same = set(u.classes) & cl
                if same and (u.required or req):
                    new["class"] += 1                              # 開給同一班、至少一門必修 → 違規
                elif same:
                    new["elective"] += 1                           # 同班兩門選修 → 扣分（每班有上限）
                    for k in same:
                        ee_class[k] += 1
            if r1[uid] and r1[uid] == rn:
                kept = (O[uid] & orig) if (r0[uid] == ro == rn) else set()
                new["room"] += bool((S[uid] & now) - kept)
    tv, rv, cv = new["teacher"], new["room"], new["class"]
    # 換教室規則（獨立檢查）
    from .rooms import building, catalog, is_restricted
    cat = catalog()
    people = {c.id: c.people for c in courses}
    room_rule = []
    for uid, r in RN.items():
        u, cur = U[uid], r0[uid]
        if is_restricted(u.name, cur):
            ok = r in cat["code_rooms"].get(u.code, [])
        else:
            ok = (building(r) == building(cur) and r not in set(cat["lab_rooms"])
                  and cat["capacity"].get(r, 0) >= sum(people[i] for i in u.ids))
        if not ok:
            room_rule.append(f"{u.name}：{cur}→{r}")
    conflicts, retake, same = [], 0.0, 0.0
    for p in pairs:
        if S[p.u] & S[p.l]:
            conflicts.append(p)
            if p.kind == "retake":
                retake += p.weight
            else:
                same += p.weight
    moved_periods = 0
    p1 = edge = edge_added = 0
    for uid in movable:
        u = U[uid]
        if uid in times:
            moved_periods += len(slots(u.time) - slots(times[uid]))   # 原本節次中不再使用的節數
        p1 += sum(1 for sl in S[uid] if sl.endswith("-1"))
        if u.required:
            e_now = sum(1 for sl in S[uid] if sl.rsplit("-", 1)[1] in _opt.EDGE_PERIODS)
            e_old = sum(1 for sl in O[uid] if sl.rsplit("-", 1)[1] in _opt.EDGE_PERIODS)
            edge += e_now
            edge_added += max(0, e_now - e_old)
    # 各班每日負擔（獨立計算：直接由班級時段聯集算 load_excess）
    by_class = defaultdict(set)
    for u in units:
        for k in u.classes:
            by_class[k] |= S[u.uid]
    load_rows, load_total = [], 0
    for k, occ_k in sorted(by_class.items()):
        ex = load_excess(occ_k, CLASS_BALANCE)
        n = ex["consec_excess"] + ex["daily_excess"]
        load_total += n
        if n:
            g = parse_home_class(k)
            load_rows.append({"class": k, "grade": g[1] if g else 0, "consec_excess": ex["consec_excess"],
                              "daily_excess": ex["daily_excess"],
                              "worst": max(ex["longest_run"].values()), "max_day": max(ex["per_day"].values())})
    total = (retake + same + W_MOVE * moved_periods + W_P1 * p1 + W_LOAD * load_total + W_ROOM_CHANGE * len(RN)
             + _opt.W_EE * new["elective"] + _opt.W_EDGE * edge)
    upper_hit = defaultdict(set)
    for p in conflicts:
        if p.kind == "retake":
            upper_hit[U[p.u].grade].add(p.u)
    upper_all = defaultdict(set)
    for u in units:
        if u.grades:
            upper_all[u.grade].add(u.uid)
    return {
        "objective": round(total, 2), "retake_score": round(retake, 2), "same_grade_score": round(same, 2),
        "retake_pairs": sum(p.kind == "retake" for p in conflicts),
        "same_grade_pairs": sum(p.kind == "same_grade" for p in conflicts),
        "teacher_violations": tv, "room_violations": rv, "class_required_conflicts": cv,
        "elective_overlaps_new": new["elective"], "elective_cap_violations": sum(n > _opt.CAP_EE for n in ee_class.values()),
        "room_changes": len(RN), "room_rule_violations": room_rule,
        "moved_periods": moved_periods, "movable_required_edge_periods": edge, "required_edge_added": edge_added,
        "required_edge_periods": sum(1 for u in units if u.required for sl in S[u.uid]
                                     if sl.rsplit("-", 1)[1] in _opt.EDGE_PERIODS),
        "class_load_excess": load_total, "class_load": load_rows,
        "upper_affected": {g: f"{len(upper_hit[g])}/{len(upper_all[g])}" for g in sorted(upper_all) if g >= 2},
        "_conflicts": conflicts,
    }


# ---------------- 課程標準（各屆） ----------------
@lru_cache(maxsize=1)
def _std_snapshot() -> dict:
    p = SNAPSHOT / "standards.json.gz"
    if p.exists():
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f)
    return {}


def standard(cohort: int) -> dict:
    p = RAW / str(cohort) / "standard.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")).get("四技", {})
    return _std_snapshot().get("standards", {}).get(str(cohort), {})


@lru_cache(maxsize=1)
def dept_fullnames() -> dict[str, str]:
    """本班簡稱（資工）→ 系所全名（資工系），取自 department.json。"""
    p = RAW / str(CURRENT_TERM[0]) / str(CURRENT_TERM[1]) / "department.json"
    if p.exists():
        out = {}
        for d in json.loads(p.read_text(encoding="utf-8")):
            for c in d["class"]:
                h = parse_home_class(c["name"])
                if h:
                    out.setdefault(h[0], d["name"])
        return out
    return _std_snapshot().get("dept_map", {})


def write_snapshot(cohorts=tuple(range(CURRENT_TERM[0] - 3, CURRENT_TERM[0] + 1))):
    keep = lambda d: {"credits": d["credits"], "rules": d.get("rules") or [], "courses": [
        {k: c[k] for k in ("year", "sem", "type", "name", "credit")} for c in d["courses"]]}
    data = {"dept_map": dept_fullnames(),
            "standards": {str(y): {k: keep(v) for k, v in standard(y).items()} for y in cohorts}}
    with gzip.open(SNAPSHOT / "standards.json.gz", "wt", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def cohort_check(dept: str, units: list[Unit], times: dict, courses: list[Course], year=CURRENT_TERM[0], sem=CURRENT_TERM[1]) -> list[dict]:
    full = dept_fullnames().get(dept)
    out = []
    all_names = {c.name for c in courses}
    grades_present = {g for u in units for g in u.grades}
    for g in (1, 2, 3, 4):
        cohort = year - g + 1
        if g not in grades_present:
            out.append({"grade": g, "cohort": cohort, "standard": None,
                        "note": "本學期沒有此年級的本系班級（學士班學生通常大二起分流到各系上課，請到分流後的系查看）"})
            continue
        std = standard(cohort)
        keys = [k for k in std if full and (k == full or k.startswith(full + "【"))] if full else []
        if not keys:
            out.append({"grade": g, "cohort": cohort, "standard": None, "note": "查無對應課程標準"})
            continue
        for key in keys:
            items = [c for c in std[key]["courses"] if c["year"] == str(g) and c["sem"] == str(sem) and c["type"] in REQUIRED_TYPES]
            mine = [u for u in units if g in u.grades]
            offered = {u.name for u in mine}
            missing = [c["name"] for c in items if c["name"] not in offered]
            matched = [u for u in mine if u.required and u.name in {c["name"] for c in items}]
            clash = []
            for i, a in enumerate(matched):
                for b in matched[i + 1:]:
                    if set(a.classes) & set(b.classes) and slots(times.get(a.uid, a.time)) & slots(times.get(b.uid, b.time)):
                        clash.append(f"{a.name} × {b.name}")
            out.append({"grade": g, "cohort": cohort, "standard": key,
                        "required": len(items), "credits": sum(float(c["credit"]) for c in items),
                        "missing": [{"name": n, "elsewhere": n in all_names} for n in missing],
                        "clashes": sorted(set(clash)),
                        "graduation_credits": std[key]["credits"].get("最低畢業學分數")})
    return out


# ---------------- 報告 ----------------
def report(dept: str, courses: list[Course], scenario: str = "A", time_limit: float = 20.0) -> dict:
    """scenario：A（少改動）、B（大改動）；加 R（AR、BR）＝同時允許換教室。"""
    base, rooms = scenario[0], scenario.endswith("R")
    r = solve_dept(dept, courses, base, time_limit, rooms=rooms)
    return build_report(dept, r["units"], r, courses, scenario)


def build_report(dept: str, units: list[Unit], r: dict, courses: list[Course], scenario: str) -> dict:
    """由求解結果 r（可為全校聯合解）產生單一系所的報告；units 為該系場次。"""
    base, rooms = scenario[0], scenario.endswith("R")
    uids = {u.uid for u in units}
    pairs = [p for p in r["pairs"] if p.u in uids and p.l in uids]
    risk = {k: v for k, v in r["risk"].items() if k in uids}
    r = {**r, "new_time": {k: v for k, v in r["new_time"].items() if k in uids},
         "new_room": {k: v for k, v in r["new_room"].items() if k in uids},
         "room_candidates": {k: v for k, v in r["room_candidates"].items() if k in uids}}
    U = {u.uid: u for u in units}
    movable = {u.uid for u in units if u.movable(base)}
    before = evaluate(units, {}, movable, pairs, courses)
    after = evaluate(units, r["new_time"], movable, pairs, courses, r["new_room"]) if r["new_time"] or r["status"] in ("OPTIMAL", "FEASIBLE") else before

    def conflict_rows(ev, times):
        rows = []
        for p in sorted(ev["_conflicts"], key=lambda p: -p.weight):
            if p.kind != "retake":
                continue
            u, l = U[p.u], U[p.l]
            rows.append({"upper": u.name, "upper_grade": u.grade, "upper_required": u.required,
                         "upper_time": time_text(times.get(u.uid, u.time)),
                         "lower": l.name, "lower_grade": l.grade, "lower_time": time_text(times.get(l.uid, l.time)),
                         "risk": risk[l.uid]["risk"], "alternatives": r["alt"].get(l.name, 1), "weight": p.weight})
        return rows[:40]

    moves = []
    for uid, t in r["new_time"].items():
        u = U[uid]
        new_room = r["new_room"].get(uid)
        if slots(t) != slots(u.time) or new_room:
            moves.append({"ids": u.ids, "name": u.name, "teachers": u.teachers, "rooms": u.rooms,
                          "classes": u.classes, "grade": u.grade, "required": u.required,
                          "from": time_text(u.time), "to": time_text(t),
                          "to_room": new_room, "time_changed": slots(t) != slots(u.time)})
    strip = lambda e: {k: v for k, v in e.items() if not k.startswith("_")}
    risk_rows = sorted(({"name": U[k].name, "grade": U[k].grade, "teachers": U[k].teachers,
                         "alternatives": r["alt"].get(U[k].name, 1), **v} for k, v in risk.items()),
                       key=lambda x: -x["risk"])
    # 結構性限制：低年級必修已佔用多少平日日間節次（佔滿時任何排法都無法讓高年級課完全避開）
    total = len(DAY5) * len(DAYSEQ)
    occupancy = {}
    for g in (2, 3, 4):
        occ = set()
        for u in units:
            if u.required and u.grades and u.grade < g:
                occ |= {x for x in slots(r["new_time"].get(u.uid, u.time)) if x.split("-")[0] in DAY5 and x.split("-")[1] in DAYSEQ}
        occupancy[g] = {"occupied": len(occ), "total": total}
    return {
        "dept": dept, "scenario": scenario, "status": r["status"], "seconds": r["seconds"],
        "lower_required_occupancy": occupancy,
        "units": len(units), "movable": len(movable), "shared_fixed": sum(u.shared for u in units),
        "model_objective": r["model_objective"] if r.get("dept") == dept else None,   # 全校聯合時只有全校的模型值
        "checker_objective": after["objective"],
        "before": strip(before), "after": strip(after),
        "moves": sorted(moves, key=lambda m: (m["grade"], m["name"])),
        "conflicts_before": conflict_rows(before, {}), "conflicts_after": conflict_rows(after, r["new_time"]),
        "cohorts": cohort_check(dept, units, r["new_time"], courses),
        "cohorts_before": cohort_check(dept, units, {}, courses),
        "risk": risk_rows,
        "rooms_enabled": rooms,
        "room_flexible_units": sum(1 for c in r["room_candidates"].values() if len(c) > 1),
    }


def school_groups(courses: list[Course]) -> list[tuple[str, list[Unit]]]:
    from .data import dept_units
    return [(d, dept_units(d, courses, prefix=f"{d}:")) for d in all_depts(courses)]


def school_new_conflicts(courses: list[Course], units: list[Unit], new_time: dict[str, dict],
                         new_room: dict[str, str]) -> dict:
    """全校獨立檢查：把所有系所的建議同時套用後，逐一比對每門被搬的課與全校每一門課，
    計算新增的教師撞期與教室撞期（只計原本沒有重疊的節次；不使用模型的任何結構）。"""
    t_new, r_new = {}, {}
    same_unit: dict[str, set] = defaultdict(set)          # 同一場次（合班）的課號：一起搬，不互相比對
    for u in units:
        for i in u.ids:
            same_unit[i] |= set(u.ids)
    for u in units:
        for i in u.ids:
            if u.uid in new_time:
                t_new[i] = slots(new_time[u.uid])
            if u.uid in new_room:
                r_new[i] = new_room[u.uid]
    cs = [c for c in courses if c.mask]
    O = {c.id: slots(c.time) for c in cs}
    S = {c.id: t_new.get(c.id, O[c.id]) for c in cs}
    room0 = {c.id: (c.classrooms[0] if len(c.classrooms) == 1 else None) for c in cs}
    room1 = {c.id: r_new.get(c.id, room0[c.id]) for c in cs}
    moved = (set(t_new) | set(r_new)) & set(S)
    teacher, room, ex = 0, 0, []
    by_t, by_r = defaultdict(list), defaultdict(list)
    for c in cs:
        for t in c.teachers:
            by_t[t].append(c.id)
        if room1[c.id]:
            by_r[room1[c.id]].append(c.id)
    seen = set()
    for t, ids in by_t.items():
        for a in ids:
            if a not in moved:
                continue
            for b in ids:
                if a == b or b in same_unit[a] or frozenset((a, b)) in seen:
                    continue
                seen.add(frozenset((a, b)))
                if (S[a] & S[b]) - (O[a] & O[b]):
                    teacher += 1
                    ex.append(f"教師 {t}：{a}×{b}")
    seen = set()
    for rm, ids in by_r.items():
        for a in ids:
            if a not in moved:
                continue
            for b in ids:
                if a == b or b in same_unit[a] or frozenset((a, b)) in seen:
                    continue
                seen.add(frozenset((a, b)))
                kept = (O[a] & O[b]) if room0[a] == room0[b] == rm else set()
                if (S[a] & S[b]) - kept:
                    room += 1
                    ex.append(f"教室 {rm}：{a}×{b}")
    changed = {i for i in moved if S[i] != O[i] or room1[i] != room0[i]}
    # moved_courses：實際改了時段或教室的課號；checked_courses：可搬（納入比對）的課號
    return {"teacher": teacher, "room": room, "moved_courses": len(changed), "checked_courses": len(moved),
            "examples": ex[:10]}


def all_depts(courses: list[Course]) -> list[str]:
    cnt = defaultdict(int)
    for c in courses:
        for n in c.classes:
            if (h := parse_home_class(n)):
                cnt[h[0]] += 1
    return sorted(d for d, n in cnt.items() if n >= 8)
