"""系所排課最佳化（OR-Tools CP-SAT）。

硬限制（不新增衝突）：搬動後不得「新增」教師撞期、教室撞期（單一教室的課）、同班的兩門課（至少一門必修）互相衝堂。
  同班的兩門選修（學生二選一）新增重疊改為扣分 W_EE／組，且每班最多新增 CAP_EE 組（使用者決定：接受少部分選修互撞）。
  現況中已存在的重疊一律保留、不視為錯誤——資料無法區分「真的排錯」與刻意安排
  （例：設計工作室 8–11 位老師同時段分組授課、英文系同名平行班或分流課程同時開）。
目標（最小化，與 check.evaluate 定義相同）：
   Σ 重修衝堂：高年級課 u 與低年級必修 l 衝堂 → w(u) × risk(l) / k(l)
       w(u)=2（u 為必修，重修生兩門都得修）或 1（選修）；k(l)＝全校同名課的不同時段數（可改選他班）
+  Σ 同年級選修 × 同班必修衝堂 × 0.5（只剩現況就有的重疊；新增的已是硬限制）
+  W_EE × 新增的同班選修×選修重疊組數
+  W_EDGE × 可搬必修排在第 1 節或晚間 A–D 的節數（學習與生活品質：太早、太晚的必修）
+  0.15 × 原本的上課節次中「不再使用」的節數（搬動量） + 0.05 × 可搬課排在第 1 節的節數
+  0.3 × 各班每日負擔超出節數：把「開給該班的所有課」的時段聯集視為該班學生可能面對的最重負擔，
       連續超過 3 節、每天超過 6 節的部分扣分（定義見 backend/domain/load.py；依據見 README）
現況永遠是可行解（原位置一定在選項中），並作為初始解提示 → 結果不會比現況差。
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from backend.domain.courses import Course
from backend.domain.load import Balance, windows
from backend.domain.timeslots import DAYS, PERIODS
from .data import Unit, block_options, block_slots, dept_units, same_block, slots
from .risk import risk_of
from .rooms import allowed_rooms

W_SAME, W_MOVE, W_P1 = 0.5, 0.15, 0.05
W_LOAD = 0.3
W_ROOM_CHANGE = 0.1      # 換教室的小額扣分：能不換就不換
W_EE, CAP_EE = 1.0, 1    # 同班選修×選修新增重疊：每組扣分、每班最多新增組數（校準見 experiments ee）
W_EDGE = 2.0             # 必修排在第 1 節（8:10）或晚間 A–D（18:00 後）的每節扣分（使用者決定 2026-11-28；校準見 experiments edge）
EDGE_PERIODS = ("1", "A", "B", "C", "D")   # 可搬的課只會排在平日 1–9 節，所以實際上只有第 1 節會被新排入
EDGE_HARD = False         # True：必修不得「新搬進」EDGE_PERIODS（每個區塊的這些節數不超過原本）
CLASS_BALANCE = Balance(max_consec=3, max_daily=6)
SCALE = 100


@dataclass
class Pair:
    u: str
    l: str
    weight: float
    kind: str          # retake | same_grade


def alternatives(courses: list[Course]) -> dict[str, int]:
    pats = defaultdict(set)
    for c in courses:
        if c.mask and c.people > 0:
            pats[c.name].add(tuple(sorted(slots(c.time))))
    return {k: len(v) for k, v in pats.items()}


def build_pairs(units: list[Unit], courses_by_id: dict[str, Course], alt: dict[str, int]) -> tuple[list[Pair], dict]:
    req = [l for l in units if l.required and l.grades]
    risk = {l.uid: risk_of(courses_by_id[l.ids[0]]) for l in req}
    pairs = []
    for u in units:
        if not u.grades:
            continue
        for l in req:
            if l.uid == u.uid:
                continue
            if l.grade < u.grade:
                w = (2 if u.required else 1) * risk[l.uid]["risk"] / max(alt.get(l.name, 1), 1)
                pairs.append(Pair(u.uid, l.uid, round(w, 4), "retake"))
            elif not u.required and l.grade == u.grade and set(u.classes) & set(l.classes):
                pairs.append(Pair(u.uid, l.uid, W_SAME, "same_grade"))
    return pairs, risk


def conflict_neighbors(u: Unit, other_teachers: list[str], other_rooms: list[str], other_classes: list[str],
                       other_required: bool, use_rooms: bool = True) -> bool:
    """兩個場次是否「不可同時上課」：共用教師、共用（單一）教室，或開給同一班且至少一門是必修。
    同班兩門選修另以扣分＋每班上限處理（elective_pairs）。
    同班的兩門課重疊，該班學生只能擇一：原課表全校「選修×必修」只有 5 組、「選修×選修」只有 22 組，
    顯示各系實務上避免；對應 ITC2007 課程標準模型「同一課程群組（curriculum）不可重疊」的硬限制。
    （早期版本只禁止必修×必修，結果最佳化新增約 95 組選修×必修、90 組選修×選修重疊。）
    use_rooms=False：教室改由「教室指派」的限制處理（允許換教室時）。"""
    return bool(set(u.teachers) & set(other_teachers) or (use_rooms and set(u.room_keys) & set(other_rooms))
                or (bool(set(u.classes) & set(other_classes)) and (u.required or other_required)))


def fixed_blockers(u: Unit, units: list[Unit], courses: list[Course], mov_ids: set[str], movable_uids: set[str],
                   use_rooms: bool = True, orig_by_id: dict | None = None) -> set[str]:
    """可搬場次 u 不能去的時段：與 u 不可同時上課的固定課所佔時段，扣掉「原本就重疊」的那幾節（現況保留）。"""
    us = slots(u.time)
    out = set()
    unit_of = {i: x for x in units for i in x.ids}
    for c in courses:
        if not c.mask or c.id in mov_ids or c.id in u.ids:
            continue
        x = unit_of.get(c.id)
        req = x.required if x else False
        cls = x.classes if x else []
        rooms = c.classrooms if len(c.classrooms) == 1 else []
        if conflict_neighbors(u, c.teachers, rooms, cls, req, use_rooms):
            # 只有「真正原始課表」中就重疊的節次可保留（輪流改善時，c 可能已被別系搬到新位置）
            c0 = (orig_by_id or {}).get(c.id, c)
            out |= slots(c.time) - (us & slots(c0.time))
    return out


def teacher_days(courses: list[Course]) -> dict[str, set[str]]:
    """每位老師目前在全校有課的星期（拿不到老師不能上課的時段，以此近似「會到校的日子」）。"""
    out: dict[str, set[str]] = defaultdict(set)
    for c in courses:
        if c.mask:
            days = {d for d, ps in c.time.items() if ps}
            for t in c.teachers:
                out[t] |= days
    return out


def solve_dept(dept: str, courses: list[Course], scenario: str = "A", time_limit: float = 20.0,
               rooms: bool = False, keep_days: bool = True) -> dict:
    """單一系所（其他系所視為固定）。全校聯合請用 solve_units。"""
    return solve_units([(dept, dept_units(dept, courses))], courses, scenario, time_limit, rooms, keep_days)


def solve_units(groups: list[tuple[str, list[Unit]]], courses: list[Course], scenario: str = "A",
                time_limit: float = 20.0, rooms: bool = False, keep_days: bool = True,
                hints: dict[str, dict] | None = None, room_hints: dict[str, str] | None = None,
                orig_courses: list[Course] | None = None, keep_option: bool = False) -> dict:
    """可同時最佳化多個系所（全校聯合）：跨系的教師、教室衝突在同一個模型中處理。
    groups：[(系所, 該系場次)]；場次 uid 須唯一（全校聯合時以「系所:」為前綴）。
    rooms=True：同時調整教室（規則見 rooms.py）；教室撞期改由「每間教室、每一節的使用數」限制。
    keep_days=True：課只能搬到「該課所有老師目前都有授課的星期」（或原本的星期）。
    hints：場次 uid → 建議時段（例如各系分開求解的結果），作為初始解提示。
    keep_option=True：學生角度的最壞情況保證（max-min）——每個 2 年級以上的班 × 同系低年級必修，
    若原課表至少有一班（全校同名課）不與本班必修衝堂，最佳化後仍至少一班（預設關閉，見 experiments equity）。
    orig_courses：真正的原始課表。輪流改善時 courses 是「其他系已搬動」的狀態，
    「原本就重疊、可保留」只能以原始課表判斷，否則本系的課可能回到已被他系佔用的原時段。"""
    t0 = time.time()
    by_id = {c.id: c for c in courses}
    orig_by_id = {c.id: c for c in (orig_courses or courses)}
    units = [u for _, us in groups for u in us]
    units_of = {u.uid: us for _, us in groups for u in us}           # 該場次所屬系所的全部場次
    dept_of = {u.uid: d for d, us in groups for u in us}
    U = {u.uid: u for u in units}
    mov = [u for u in units if u.movable(scenario)]
    mov_uids = {u.uid for u in mov}
    mov_ids = {i for u in mov for i in u.ids}
    alt = alternatives(courses)
    pairs, risk = [], {}
    for _, us in groups:
        p_, r_ = build_pairs(us, by_id, alt)
        pairs += p_
        risk.update(r_)
    tdays = teacher_days(courses) if keep_days else {}

    # 允許換教室的場次與其候選教室（第一個是目前教室）
    cur_rooms = {r for c in courses for r in c.classrooms}
    need = {u.uid: sum(by_id[i].people for i in u.ids) for u in units}
    R = {}
    if rooms:
        for u in mov:
            if len(u.rooms) == 1:
                R[u.uid] = allowed_rooms(u.name, u.code, u.rooms, need[u.uid], cur_rooms)
    use_rooms = not rooms

    m = cp_model.CpModel()
    x: dict[tuple[str, int], list] = {}
    occ = defaultdict(list)
    obj = []
    hint_slots = {uid: slots(t) for uid, t in (hints or {}).items()}
    for u in mov:
        blocked = fixed_blockers(u, units_of[u.uid], courses, mov_ids, mov_uids, use_rooms, orig_by_id)
        ok_days = None
        if keep_days and u.teachers:
            ok_days = set.intersection(*(tdays.get(t, set()) for t in u.teachers)) | {b.day for b in u.blocks}
        for bi, b in enumerate(u.blocks):
            opts = []
            for o in block_options(b):
                orig = same_block(o, b)
                s = block_slots(o)
                if s & blocked or (ok_days is not None and o.day not in ok_days and not orig):
                    continue                     # 原時段若已被他系搬入的課佔用，也不能回去
                if EDGE_HARD and u.required and not orig and \
                        sum(o.periods.count(p) for p in EDGE_PERIODS) > sum(b.periods.count(p) for p in EDGE_PERIODS):
                    continue                     # 必修不新搬進第 1／9 節
                v = m.NewBoolVar(f"{u.uid}_{bi}_{o.day}{o.periods[0]}")
                hs = hint_slots.get(u.uid)
                m.AddHint(v, (1 if s <= hs else 0) if hs is not None else (1 if orig else 0))
                opts.append((o, v))
                for sl in s:
                    occ[(u.uid, sl)].append(v)
                obj.append((W_P1 * o.periods.count("1")
                            + (W_EDGE * sum(o.periods.count(p) for p in EDGE_PERIODS) if u.required else 0), v))
            m.AddExactlyOne(v for _, v in opts)
            x[(u.uid, bi)] = opts
        for sl in {k[1] for k in occ if k[0] == u.uid}:
            m.Add(sum(occ[(u.uid, sl)]) <= 1)                       # 自己的區塊不重疊
        for sl in slots(u.time):                                     # 搬動量
            obj.append((W_MOVE, 1 - sum(occ.get((u.uid, sl), []))))
        if len({b.day for b in u.blocks}) == len(u.blocks) > 1:     # 原本分在不同天 → 維持
            for d in {o.day for i in range(len(u.blocks)) for o, _ in x[(u.uid, i)]}:
                m.Add(sum(v for i in range(len(u.blocks)) for o, v in x[(u.uid, i)] if o.day == d) <= 1)

    poss: dict[str, set] = defaultdict(set)
    for (uid_, sl_) in occ:
        poss[uid_].add(sl_)

    def possible(uid):
        if uid in mov_uids:
            return poss[uid]
        return slots(U[uid].time)

    def occ_expr(uid: str, sl: str):
        if uid in mov_uids:
            return occ.get((uid, sl), []), 0
        return [], 1 if sl in slots(U[uid].time) else 0

    # 可搬 × 可搬：不可同時上課且原本不重疊 → 不得重疊
    for i, u in enumerate(mov):
        for v in mov[i + 1:]:
            if not conflict_neighbors(u, v.teachers, v.room_keys, v.classes, v.required, use_rooms):
                continue
            kept = slots(u.time) & slots(v.time)                     # 現況已重疊的節次：保留
            for sl in (possible(u.uid) & possible(v.uid)) - kept:
                m.Add(sum(occ[(u.uid, sl)]) + sum(occ[(v.uid, sl)]) <= 1)

    # 同班選修 × 選修：新增重疊（原本不重疊的節次）→ 扣分 W_EE／組，每班最多 CAP_EE 組
    n_ee = 0
    ee_by_class: dict[str, list] = defaultdict(list)
    for u, v in elective_pairs(mov, units):
        kept = slots(u.time) & slots(v.time)
        common = (possible(u.uid) & possible(v.uid)) - kept
        if not common:
            continue
        y = m.NewBoolVar(f"ee_{u.uid}_{v.uid}")
        for sl in common:
            a, ca = occ_expr(u.uid, sl)
            b, cb = occ_expr(v.uid, sl)
            m.Add(y >= sum(a) + ca + sum(b) + cb - 1)
        obj.append((W_EE, y))
        n_ee += 1
        for k in set(u.classes) & set(v.classes):
            ee_by_class[k].append(y)
    for ys in ee_by_class.values():
        if len(ys) > CAP_EE:
            m.Add(sum(ys) <= CAP_EE)

    ry: dict[str, dict[str, object]] = {}
    if rooms:
        unit_of = {i: x_.uid for x_ in units for i in x_.ids}
        sess = lambda c: unit_of.get(c.id, "c" + c.id)
        orig_occ: dict[tuple[str, str], set] = defaultdict(set)      # (教室, 節次) → 原始課表的場次
        cur_occ: dict[tuple[str, str], set] = defaultdict(set)       # (教室, 節次) → 目前（他系可能已搬動）的場次
        for c in orig_by_id.values():
            if c.mask and len(c.classrooms) == 1:
                for sl in slots(c.time):
                    orig_occ[(c.classrooms[0], sl)].add(sess(c))
        for c in courses:
            if c.mask and len(c.classrooms) == 1:
                for sl in slots(c.time):
                    cur_occ[(c.classrooms[0], sl)].add(sess(c))
        for uid, cand in R.items():
            if len(cand) > 1:
                ry[uid] = {r: m.NewBoolVar(f"room_{uid}_{r}") for r in cand}
                m.AddExactlyOne(ry[uid].values())
                want = (room_hints or {}).get(uid, cand[0])
                for r, v in ry[uid].items():
                    m.AddHint(v, 1 if r == want else 0)
                obj.append((W_ROOM_CHANGE, 1 - ry[uid][cand[0]]))
            else:
                ry[uid] = {cand[0]: 1}
        for r in {r for cand in R.values() for r in cand}:
            users = [uid for uid, cand in R.items() if r in cand]
            for sl in set().union(*(possible(uid) for uid in users)):
                orig = orig_occ.get((r, sl), set())
                base = sum(1 for ss in cur_occ.get((r, sl), set()) if ss not in R)   # 目前固定在這間教室的場次
                terms = []
                for uid in users:
                    o = occ.get((uid, sl), [])
                    if not o:
                        continue
                    yr = ry[uid][r]
                    if isinstance(yr, int):
                        term = sum(o)
                    else:
                        term = m.NewBoolVar("")
                        m.Add(term >= sum(o) + yr - 1)
                    if len(orig) >= 2 and uid not in orig:
                        m.Add(term == 0)                                 # 現況已重疊的節次：只允許原本在那裡的場次
                    terms.append(term)
                if terms:
                    m.Add(sum(terms) + base <= max(1, len(orig)))

    const = 0.0
    for p in pairs:
        common = possible(p.u) & possible(p.l)
        if not common:
            continue
        if p.u not in mov_uids and p.l not in mov_uids:
            const += p.weight
            continue
        y = m.NewBoolVar(f"pair_{p.u}_{p.l}")
        for sl in common:
            a, ca = occ_expr(p.u, sl)
            b, cb = occ_expr(p.l, sl)
            m.Add(y >= sum(a) + ca + sum(b) + cb - 1)
        obj.append((p.weight, y))

    # 各班每日負擔：班級時段聯集 U_k[s] ≥ 每門可搬課的佔用；有固定課佔用的節次為常數 1
    class_units = defaultdict(list)
    for u in units:
        for k in u.classes:
            class_units[k].append(u.uid)
    B = CLASS_BALANCE
    for k, uids in class_units.items():
        uv: dict[str, object] = {}
        for sl in set().union(*(possible(uid) for uid in uids)):
            if any(uid not in mov_uids and sl in slots(U[uid].time) for uid in uids):
                uv[sl] = 1
                continue
            vs = [v for uid in uids if uid in mov_uids for v in occ.get((uid, sl), [])]
            if vs:
                b = m.NewBoolVar("")
                for v in vs:
                    m.Add(b >= v)
                uv[sl] = b
        for w in windows(B.max_consec):
            if not all(s in uv for s in w):
                continue
            terms = [uv[s] for s in w]
            if all(isinstance(t, int) for t in terms):
                const += W_LOAD
                continue
            z = m.NewBoolVar("")
            m.Add(z >= sum(terms) - B.max_consec)
            obj.append((W_LOAD, z))
        for d in DAYS:
            day = [uv[f"{d}-{p}"] for p in PERIODS if f"{d}-{p}" in uv]
            if len(day) <= B.max_daily:
                continue
            if all(isinstance(t, int) for t in day):
                const += W_LOAD * (len(day) - B.max_daily)
                continue
            e = m.NewIntVar(0, len(day), "")
            m.Add(e >= sum(day) - B.max_daily)
            obj.append((W_LOAD, e))

    n_keep = add_keep_option(m, courses, orig_by_id, mov, occ, poss) if keep_option else 0

    m.Minimize(sum(int(round(w * SCALE)) * v for w, v in obj if w))   # v 可為變數或線性式
    sv = cp_model.CpSolver()
    sv.parameters.max_time_in_seconds = time_limit
    sv.parameters.num_workers = 8
    st = sv.Solve(m)
    status = sv.StatusName(st)
    bound = sv.BestObjectiveBound() / SCALE + const if st in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
    if st == cp_model.FEASIBLE:
        # 未證明最佳時，輔助變數（衝堂標記、負擔超出量）可能沒有收緊，回報的目標值會偏高。
        # 固定課表後再解一次，只讓輔助變數收緊 → 回報值＝這份課表的真實分數（與獨立檢查器可比）。
        for opts in x.values():
            for _, v in opts:
                m.Add(v == sv.Value(v))
        for rs in ry.values():
            for v in rs.values():
                if not isinstance(v, int):
                    m.Add(v == sv.Value(v))
        sv2 = cp_model.CpSolver()
        sv2.parameters.max_time_in_seconds = 10.0
        sv2.parameters.num_workers = 8
        if sv2.Solve(m) in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            sv = sv2

    new_time = {}
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for u in mov:
            t = {d: [] for d in ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]}
            for bi in range(len(u.blocks)):
                for o, v in x[(u.uid, bi)]:
                    if sv.Value(v):
                        t[o.day] += o.periods
            new_time[u.uid] = t
    new_room = {}
    if new_time:
        for uid, rs in ry.items():
            for r, v in rs.items():
                if (v if isinstance(v, int) else sv.Value(v)) and r != R[uid][0]:
                    new_room[uid] = r
    return {
        "dept": groups[0][0] if len(groups) == 1 else "全校", "dept_of": dept_of,
        "scenario": scenario, "status": status, "seconds": round(time.time() - t0, 2),
        "model_objective": round(sv.ObjectiveValue() / SCALE + const, 2) if new_time else None,
        "units": units, "pairs": pairs, "risk": risk, "new_time": new_time, "alt": alt,
        "new_room": new_room, "room_candidates": R, "need": need,
        "bound": round(bound, 2) if bound is not None else None,   # CP-SAT 證明的下界：真正最佳值 ≥ 此值
        "keep_option_constraints": n_keep, "elective_pair_vars": n_ee,
    }


def elective_pairs(mov: list[Unit], units: list[Unit]):
    """(可搬選修, 同班的另一門選修)，每組一次。"""
    el = [u for u in units if not u.required and u.classes]
    seen = set()
    for u in mov:
        if u.required or not u.classes:
            continue
        for v in el:
            k = frozenset((u.uid, v.uid))
            if v.uid != u.uid and k not in seen and set(u.classes) & set(v.classes):
                seen.add(k)
                yield u, v


def option_combos(courses: list[Course]) -> list[tuple[str, list[str], str, list[str]]]:
    """(班名, 該班必修課號, 低年級必修課名, 全校同名且有開的課號)：2 年級以上的班 × 同系較低年級班的必修。"""
    from backend.sim.population import all_home_classes
    by_id = {c.id: c for c in courses}
    by_name: dict[str, list[str]] = defaultdict(list)
    for c in courses:
        if c.mask and c.people > 0:
            by_name[c.name].append(c.id)
    classes = all_home_classes(courses)
    out = []
    for C in classes:
        if C.grade < 2:
            continue
        own = [i for i in C.required if i in by_id]
        lower = sorted({by_id[i].name for L in classes if L.dept == C.dept and L.grade < C.grade
                        for i in L.required if i in by_id})
        for n in lower:
            secs = [i for i in by_name.get(n, []) if i not in set(own)]
            if secs:
                out.append((C.name, own, n, secs))
    return out


def add_keep_option(m, courses, orig_by_id, mov, occ, poss) -> int:
    """原本至少有一班可修（不與本班必修衝堂）的組合，最佳化後仍至少一班。回傳加入的組合數。"""
    by_id = {c.id: c for c in courses}
    mov_of = {i: u.uid for u in mov for i in u.ids}

    def poss_id(i):
        return poss[mov_of[i]] if i in mov_of else slots(by_id[i].time)

    def occ_id(i, sl):
        if i in mov_of:
            return occ.get((mov_of[i], sl), []), 0
        return [], 1 if sl in slots(by_id[i].time) else 0

    n = 0
    for _, own, _, secs in option_combos(courses):
        orig_req = set().union(*[slots(orig_by_id[i].time) for i in own if i in orig_by_id])
        free0 = [s for s in secs if s in orig_by_id and not (slots(orig_by_id[s].time) & orig_req)]
        if not free0:
            continue
        involved = set(own) | set(free0)
        if not involved & set(mov_of):
            continue                                   # 全部固定：狀態不會變
        req_poss = set().union(*[poss_id(i) for i in own]) if own else set()
        if any(s not in mov_of and not (poss_id(s) & req_poss) for s in free0):
            continue                                   # 有一班固定且本班必修不可能搬過去 → 一定還有一班
        fs = []
        for s in free0:
            f = m.NewBoolVar("")
            for r in own:
                for sl in poss_id(s) & poss_id(r):
                    a, ca = occ_id(s, sl)
                    b, cb = occ_id(r, sl)
                    if ca and cb:
                        m.Add(f == 0)
                    else:
                        m.Add(f + sum(a) + ca + sum(b) + cb <= 2)
            fs.append(f)
        m.AddBoolOr(fs)
        n += 1
    return n
