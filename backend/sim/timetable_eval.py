"""階段一：以代理人模擬評估排課方案（現況 vs 排課最佳化 A／B／AR／BR）。

目的：排課最佳化的目標「重修衝堂分數」是代理指標（數衝堂的課程組合），這裡改用模擬直接看
「學生實際修不修得到」：同一批模擬學生在不同課表下選課，比較結果。

與 engine.run_once 的差異：
1. 課表：套用 reports/timetable 的搬動建議（time_changed 的課改時段與 mask）。
2. 重修生（假設，無不及格資料）：2 年級以上的學生，對同系較低年級的每門本學期必修，
   以機率 p = base_p × 重修風險 / 平均風險（上限 0.5）需要重修；重修風險＝排課最佳化使用的退選率代理指標。
   重修＝全校同名課任選一班：不得與本班必修衝堂（選課機制本身就禁止）、每門至多一班，
   效用 RETAKE_U 遠高於選修（優先處理），時段厭惡仍影響選哪一班。
   名額：該班名額 − 模擬中預排的本班人數（至少 0），可加簽；另有 unlimited（只看課表是否允許）。
3. 共同隨機數：母體與重修需求、效用雜訊、選課過程各用獨立亂數流；各方案用同一個 seed
   → 同一批學生、同樣的重修需求，差異只來自課表（選課過程的事件順序仍會不同）。
4. 生活品質：每位學生最終課表的第 1 節節數、晚間（A–D）節數、第 9 節節數、到校天數；必修另計。

python -m backend.sim.timetable_eval --seeds 3 [--base-p 0.05] [--capacity remaining|unlimited]
輸出：reports/sim_timetable/eval_{capacity}_p{base_p}.json
"""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from dataclasses import replace

import numpy as np

from backend.config import CURRENT_TERM
from backend.domain.timeslots import mask_from_time, slots_of
from backend.ingest.load import ROOT, course_dept, load_term
from backend.timetable.risk import risk_of
from backend.timetable.run_school import parse_time_text
from backend.timetable.teacher_index import merge_moves
from .agents import UtilityAgent
from .calibrate import load_alpha
from .engine import clean
from .mechanisms.base import Seat
from .mechanisms.ntut import NTUTConfig, run_ntut
from .population import all_home_classes, generate
from .utility import Betas, elective_pool

REPORTS = ROOT / "reports" / "timetable"
OUT = ROOT / "reports" / "sim_timetable"
SCENARIOS = ["現況", "A", "B", "AR", "BR"]
RETAKE_U = 10.0                # 重修的基本效用（選修校準後約 −3～3，保留效用 0）
EVENING = set("ABCD")       # 晚間（18:00 後）；第 9 節（17:10）另計


def plan_courses(courses, sc: str, report_dir=REPORTS) -> list:
    """套用方案 sc 的搬動建議；「現況」原樣回傳。"""
    if sc == "現況":
        return list(courses)
    new = {}
    for m in merge_moves(report_dir, sc):
        if m.get("time_changed", True):
            t = parse_time_text(m["to"])
            for i in m["ids"]:
                new[i] = t
    return [replace(c, time=new[c.id], mask=mask_from_time(new[c.id])) if c.id in new else c for c in courses]


def retake_catalog(courses):
    """(系, 年級) → 較低年級必修課名；課名 → 全校有開的班；課名 → 平均重修風險。與 optimize.option_combos 同一定義。"""
    by_id = {c.id: c for c in courses}
    classes = all_home_classes(courses)
    lower = {}
    for d, g in {(C.dept, C.grade) for C in classes}:
        lower[(d, g)] = sorted({by_id[i].name for L in classes if L.dept == d and L.grade < g
                                for i in L.required if i in by_id})
    secs = defaultdict(list)
    for c in courses:
        if c.mask and c.people > 0:
            secs[c.name].append(c.id)
    names = {n for v in lower.values() for n in v}
    risk = {n: float(np.mean([risk_of(by_id[i])["risk"] for i in secs[n]])) for n in names if secs[n]}
    return lower, secs, risk


def sample_needs(students, catalog, rng, base_p: float) -> dict[int, list[str]]:
    """每位學生要重修的課名。亂數用量只取決於學生與課名（與課表無關）→ 各方案相同。"""
    lower, secs, risk = catalog
    mean = float(np.mean(list(risk.values()))) if risk else 1.0
    out = {}
    for s in students:
        names = lower.get((s.dept, s.grade), []) if s.grade >= 2 else []
        u = rng.random(len(names))
        own = set(s.required)
        out[s.sid] = [n for n, x in zip(names, u)
                      if n in risk and x < min(0.5, base_p * risk[n] / mean) and any(i not in own for i in secs[n])]
    return out


def run_eval_once(courses, sc: str, seed: int, base_p=0.05, capacity="remaining", alpha=None,
                  betas: Betas | None = None, ntut: NTUTConfig | None = None, catalog=None, trace: int = 0) -> dict:
    """trace>0：另回傳前 trace 位（依 sid 均勻取樣）有重修需求的學生逐門結果，供網站逐人檢視。"""
    betas, ntut = betas or Betas(), ntut or NTUTConfig()
    cs = plan_courses(courses, sc)
    by_id = {c.id: c for c in cs}
    catalog = catalog or retake_catalog(courses)          # 課名與班別不隨課表改變
    _, secs, _ = catalog
    r_pop, r_util, r_mech = (np.random.default_rng(x) for x in np.random.SeedSequence(seed).spawn(3))
    students = generate(cs, r_pop, 1.0)
    needs = sample_needs(students, catalog, r_pop, base_p)
    pool = elective_pool(cs, alpha)
    seats = {f.id: Seat(f.id, max(1, round(by_id[f.id].capacity)), f.credit, f.mask, dept=f.dept, general=f.general)
             for f in pool.feats}
    pre = defaultdict(int)                                # 各班預排的本班人數（模擬母體）
    for s in students:
        for cid in s.required:
            pre[cid] += 1
    for n in sorted({n for v in needs.values() for n in v}):
        for cid in secs[n]:
            c = by_id[cid]
            if cid not in seats:
                cap = 10 ** 6 if capacity == "unlimited" else max(0, c.capacity - pre[cid])
                seats[cid] = Seat(cid, cap, c.credit, c.mask, dept=course_dept(c), general=False)
            seats[cid].group = "重修:" + n
    base_masks, budgets, wishlists = {}, {}, {}
    for s in students:
        m = 0
        for cid in s.required:
            m |= by_id[cid].mask
        base_masks[s.sid] = m
        wl = UtilityAgent(s, pool, betas, r_util, 15).wishlist()
        extra = 0.0
        for n in needs[s.sid]:
            ids = secs[n]
            g = r_util.gumbel(size=len(ids))              # 亂數用量固定（與課表無關）
            for cid, e in zip(ids, g):
                sl = slots_of(by_id[cid].mask)
                v = (RETAKE_U - betas.early * s.early_aversion * sum(p == "1" for _, p in sl) / 2
                     - betas.evening * s.evening_aversion * sum(p in EVENING for _, p in sl) / 2 + betas.noise * e)
                wl.append((cid, float(v)))
            extra += max(by_id[i].credit for i in ids)
        wishlists[s.sid] = sorted(wl, key=lambda x: -x[1])
        budgets[s.sid] = max(0.0, s.credit_target - sum(by_id[c].credit for c in s.required)) + extra
    out = run_ntut(students, wishlists, seats, base_masks, budgets, r_mech, ntut)
    return summarize_eval(students, needs, out, seats, base_masks, by_id, secs, trace=trace)


def _time(c) -> str:
    from backend.timetable.check import time_text
    return time_text(c.time)


def summarize_eval(students, needs, out, seats, base_masks, by_id, secs, trace: int = 0) -> dict:
    n_need = n_feas = n_got = 0
    by_dept = defaultdict(lambda: [0, 0, 0])
    by_class = defaultdict(lambda: [0, 0, 0])
    with_need = [s for s in students if needs[s.sid]]
    step = max(1, len(with_need) // trace) if trace else 0
    traced = {s.sid for s in with_need[::step][:trace]} if trace else set()
    traces = []
    st_all, st_need = 0, 0
    by_grade = defaultdict(lambda: [0, 0, 0])             # 年級 → [需求, 課表可行, 取得]
    early_req = late_req = p9_req = early_all = late_all = days_all = 0
    elect_cr = 0.0
    for s in students:
        held = out.enrolled[s.sid]
        groups = {seats[h].group for h in held if seats[h].group}
        ok_all = True
        for n in needs[s.sid]:
            feas = any(not (by_id[i].mask & base_masks[s.sid]) for i in secs[n] if i not in s.required)
            got = ("重修:" + n) in groups
            n_need += 1
            n_feas += feas
            n_got += got
            ok_all &= got
            for bg in (by_grade[s.grade], by_dept[s.dept], by_class[s.home_class]):
                bg[0] += 1
                bg[1] += feas
                bg[2] += got
            if s.sid in traced:
                h = next((x for x in held if seats[x].group == "重修:" + n), None)
                free = [i for i in secs[n] if i not in s.required and not (by_id[i].mask & base_masks[s.sid])]
                traces.append({"sid": s.sid, "class": s.home_class, "course": n, "sections": len(secs[n]),
                               "free_sections": len(free),
                               "result": "選上" if h else ("課表上沒有不衝堂的班" if not feas else "名額已滿"),
                               "got": f"{by_id[h].name}（{_time(by_id[h])}）" if h else None,
                               "free_full": [f"{_time(by_id[i])} {len(seats[i].enrolled)}/{seats[i].capacity}"
                                             for i in free][:6] if not h else []})
        if needs[s.sid]:
            st_need += 1
            st_all += ok_all
        elect_cr += sum(seats[h].credit for h in held if not seats[h].group)
        m = base_masks[s.sid]
        for h in held:
            m |= seats[h].mask
        sl_req, sl = slots_of(base_masks[s.sid]), slots_of(m)
        early_req += sum(p == "1" for _, p in sl_req)
        late_req += sum(p in EVENING for _, p in sl_req)
        p9_req += sum(p == "9" for _, p in sl_req)
        early_all += sum(p == "1" for _, p in sl)
        late_all += sum(p in EVENING for _, p in sl)
        days_all += len({d for d, _ in sl})
    N = max(len(students), 1)
    return {
        "students": len(students), "retake_students": st_need, "retake_needs": n_need,
        "retake_feasible_rate": n_feas / max(n_need, 1),          # 課表上至少一班不與本班必修衝堂
        "retake_success_rate": n_got / max(n_need, 1),            # 實際選上（含名額競爭）
        "retake_success_given_feasible": n_got / max(n_feas, 1),
        "retake_students_all_ok": st_all / max(st_need, 1),       # 所有重修都選上的學生比例
        "retake_by_grade": {g: {"needs": a, "feasible": b / max(a, 1), "success": c / max(a, 1)}
                            for g, (a, b, c) in sorted(by_grade.items())},
        "retake_by_dept": {d: {"needs": a, "feasible": b / max(a, 1), "success": c / max(a, 1)}
                           for d, (a, b, c) in sorted(by_dept.items())},
        "retake_by_class": {d: {"needs": a, "feasible": b / max(a, 1), "success": c / max(a, 1)}
                            for d, (a, b, c) in sorted(by_class.items())},
        "traces": traces,
        "elective_credits_mean": elect_cr / N,
        "required_early_periods_mean": early_req / N, "required_evening_periods_mean": late_req / N,
        "required_p9_periods_mean": p9_req / N,
        "early_periods_mean": early_all / N, "evening_periods_mean": late_all / N, "days_on_campus_mean": days_all / N,
    }


def evaluate(seeds=(0, 1, 2), base_p=0.05, capacity="remaining", scenarios=SCENARIOS) -> dict:
    courses = list(load_term(*CURRENT_TERM))
    alpha = load_alpha(*CURRENT_TERM)
    catalog = retake_catalog(courses)
    runs = {sc: [] for sc in scenarios}
    for sd in seeds:
        for sc in scenarios:
            t0 = time.time()
            r = run_eval_once(courses, sc, sd, base_p, capacity, alpha, catalog=catalog, trace=40 if sd == seeds[0] else 0)
            r["seconds"] = round(time.time() - t0, 1)
            runs[sc].append(r)
            print(sc, sd, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()
                           if not isinstance(v, (dict, list))}, flush=True)
    keys = [k for k, v in runs[scenarios[0]][0].items() if isinstance(v, (int, float)) and k != "seconds"]
    summ = {}
    for sc in scenarios:
        summ[sc] = {k: {"mean": float(np.mean([r[k] for r in runs[sc]])),
                        "min": float(np.min([r[k] for r in runs[sc]])),
                        "max": float(np.max([r[k] for r in runs[sc]]))} for k in keys}
        for key in ("retake_by_grade", "retake_by_dept", "retake_by_class"):   # 各 seed 平均
            names = sorted({d for r in runs[sc] for d in r[key]}, key=str)
            summ[sc][key] = {d: {m: float(np.mean([r[key].get(d, {}).get(m, 0) for r in runs[sc]]))
                                 for m in ("needs", "feasible", "success")} for d in names}
        if sc != scenarios[0]:                         # 與現況的成對差（同 seed＝同一批學生）
            summ[sc]["paired_diff_vs_now"] = {
                k: {"mean": float(np.mean(d := [a[k] - b[k] for a, b in zip(runs[sc], runs[scenarios[0]])])),
                    "min": float(np.min(d)), "max": float(np.max(d))} for k in keys}
    res = {"seeds": list(seeds), "base_p": base_p, "capacity": capacity, "retake_utility": RETAKE_U,
           "calibrated": alpha is not None, "summary": summ, "runs": runs}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"eval_{capacity}_p{base_p}.json").write_text(json.dumps(clean(res), ensure_ascii=False, indent=1),
                                                         encoding="utf-8")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--base-p", type=float, default=0.05)
    ap.add_argument("--capacity", choices=["remaining", "unlimited"], default="remaining")
    ap.add_argument("--scenarios", nargs="*", default=SCENARIOS)
    a = ap.parse_args()
    evaluate(tuple(range(a.seeds)), a.base_p, a.capacity, a.scenarios)


if __name__ == "__main__":
    main()


def beta_sensitivity(seeds=(0, 1), sc="A") -> dict:
    """偏好參數（無資料可估、屬假設）改變時，「方案 sc 比現況改善多少」是否穩定。
    注意：α 以 noise=1 校準；只改 noise 而不重新校準 α 並不一致，該列僅供參考。"""
    from dataclasses import replace as rp
    courses = list(load_term(*CURRENT_TERM))
    alpha, catalog = load_alpha(*CURRENT_TERM), retake_catalog(courses)
    cases = {"基準": Betas(), "不在乎早晚課": rp(Betas(), early=0, evening=0), "非常討厭早晚課": rp(Betas(), early=3, evening=3),
             "跨系成本 0": rp(Betas(), cross_dept=0), "跨系成本 3": rp(Betas(), cross_dept=3), "隨機性×2（未重新校準）": rp(Betas(), noise=2)}
    out = {}
    for k, b in cases.items():
        a = [run_eval_once(courses, "現況", sd, betas=b, alpha=alpha, catalog=catalog)["retake_success_rate"] for sd in seeds]
        c = [run_eval_once(courses, sc, sd, betas=b, alpha=alpha, catalog=catalog)["retake_success_rate"] for sd in seeds]
        out[k] = {"now": float(np.mean(a)), sc: float(np.mean(c)), "diff": float(np.mean(c) - np.mean(a))}
        print(k, out[k], flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"beta_sensitivity_{sc}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
