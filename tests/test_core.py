import numpy as np
import pytest

from backend.domain.courses import parse_notes_limit
from backend.domain.timeslots import mask_from_time, slots_of
from backend.ingest.load import load_term, parse_home_class
from backend.recommend.solver import solve
from backend.sim.calibrate import load_alpha
from backend.sim.engine import SimConfig, run_once
from backend.sim.mechanisms.base import Seat
from backend.sim.mechanisms.fcfs import FCFSConfig, run_fcfs
from backend.sim.population import Student


def test_mask_roundtrip_and_conflict():
    a = mask_from_time({"mon": ["3", "4"], "tue": ["N"]})
    b = mask_from_time({"mon": ["4"]})
    c = mask_from_time({"mon": ["5"]})
    assert slots_of(a) == [("mon", "3"), ("mon", "4"), ("tue", "N")]
    assert a & b and not (a & c)


def test_notes_limit():
    assert parse_notes_limit("限40人") == 40
    assert parse_notes_limit("本課程上限 30 人") == 30
    assert parse_notes_limit("限本系生70人修") == 70
    assert parse_notes_limit("限五專學生修習") is None


def test_home_class():
    assert parse_home_class("電子三甲") == ("電子", 3, "甲")
    assert parse_home_class("工設一") == ("工設", 1, "")
    assert parse_home_class("電機所") is None


def _student(sid, reaction):
    return Student(sid, "x一", "x", 1, [], 6, 0, 0, 0, reaction)


def test_fcfs_invariants_and_order():
    seats = {"A": Seat("A", 1, 3, mask_from_time({"mon": ["1"]})),
             "B": Seat("B", 5, 3, mask_from_time({"mon": ["1"]}))}   # A、B 衝堂
    studs = [_student(i, r) for i, r in enumerate([0.01, 5, 10])]
    wl = {s.sid: [("A", 2.0), ("B", 1.0)] for s in studs}
    out = run_fcfs(studs, wl, seats, {s.sid: 0 for s in studs}, {s.sid: 6 for s in studs},
                   np.random.default_rng(0), FCFSConfig(arrival_sigma=0.01))
    assert len(seats["A"].enrolled) <= 1
    assert out.enrolled[0] == ["A"]                         # 最快者拿到 A
    for sid, got in out.enrolled.items():
        assert not ("A" in got and "B" in got)              # 不衝堂


@pytest.fixture(scope="module")
def courses():
    return list(load_term(115, 1))


def test_sim_reproducible_and_capacity(courses):
    cfg = SimConfig(scale=0.2, alpha=load_alpha(115, 1), mechanism="fcfs")
    s1, _, ct = run_once(courses, cfg, 7, return_tables=True)
    s2 = run_once(courses, cfg, 7)
    assert s1["welfare_mean"] == s2["welfare_mean"]
    assert (ct.enrolled <= ct.capacity).all()


def test_solver_no_conflict(courses):
    pool = [c for c in courses if c.mask and c.credit > 0][:200]
    scores = {c.id: 1.0 for c in pool}
    sols = solve(pool, scores, 10, 20, k=2)
    assert sols
    for s in sols:
        cs = [c for c in pool if c.id in s["courses"]]
        m = 0
        for c in cs:
            assert not (m & c.mask)
            m |= c.mask
        assert 10 <= s["credits"] <= 20
    if len(sols) == 2:
        assert set(sols[0]["courses"]) != set(sols[1]["courses"])


# ---------- 第二輪：名額分層與北科制度 ----------
from backend.ingest.load import detect_ceiling, estimate_capacity
from backend.domain.courses import from_raw
from backend.sim.mechanisms.ntut import NTUTConfig, run_ntut


def test_detect_ceiling():
    assert detect_ceiling([40, 50, 51, 30]) == 50 or detect_ceiling([40, 50, 51, 30]) == 51
    assert detect_ceiling([10, 50]) is None          # 最大值只出現一次
    assert detect_ceiling([60]) is None


def _raw(cid, people, notes=""):
    return {"id": cid, "code": "C" + cid, "name": {"zh": cid}, "credit": "3", "courseType": "★",
            "class": [{"name": "資工三"}], "teacher": [{"name": "T"}], "classroom": [{"name": "R1"}],
            "time": {"mon": ["1"]}, "people": str(people), "notes": notes}


def test_capacity_priority(monkeypatch):
    import backend.ingest.load as L
    cs = [from_raw(_raw("1", 30, "限40人")), from_raw(_raw("2", 30)), from_raw(_raw("3", 30))]
    monkeypatch.setattr(L, "load_overrides", lambda: {"C1|T": 99, "C3|T": 25})
    estimate_capacity(cs, [], {"C2|T": [45, 45, 20]})
    assert (cs[0].capacity, cs[0].capacity_source) == (99, "teacher")      # 教師回報優先於備註
    assert cs[1].capacity_source == "ceiling" and cs[1].capacity == 45
    assert (cs[2].capacity, cs[2].capacity_source) == (25, "teacher")      # 可小於實際人數（加簽）


def _st(sid, dept, reaction=1.0):
    return Student(sid, dept + "三", dept, 3, [], 3, 0, 0, 0, reaction)


def _seat(cid, cap, dept, general=False, day="mon"):
    return Seat(cid, cap, 3, mask_from_time({day: ["2"]}), dept=dept, general=general)


def test_ntut_priority_week_blocks_outsiders():
    seats = {"D": _seat("D", 1, "資工")}
    studs = [_st(0, "電機", 0.001), _st(1, "資工", 50)]   # 外系生最快，本系生較慢
    wl = {0: [("D", 2.0)], 1: [("D", 2.0)]}
    cfg = NTUTConfig(horizon_days=3, priority_days=7, p_request=0, exo_drop=0, arrival_sigma=0.01)
    out = run_ntut(studs, wl, seats, {0: 0, 1: 0}, {0: 3, 1: 3}, np.random.default_rng(0), cfg)
    assert out.enrolled[1] == ["D"] and out.enrolled[0] == []


def test_ntut_general_open_day0_and_capacity():
    seats = {"G": _seat("G", 2, None, general=True)}
    studs = [_st(i, d) for i, d in enumerate(["資工", "電機", "化工", "機械"])]
    wl = {s.sid: [("G", 1.0)] for s in studs}
    cfg = NTUTConfig(horizon_days=2, p_request=0, exo_drop=0)
    out = run_ntut(studs, wl, seats, {s.sid: 0 for s in studs}, {s.sid: 3 for s in studs}, np.random.default_rng(1), cfg)
    assert len(seats["G"].enrolled) == 2


def test_ntut_swap_releases_seat_and_addsign_limit():
    # A、B 衝堂；學生 0 先拿 B，A 開放（第 7 天）後換到 A → B 釋出給學生 1
    seats = {"A": _seat("A", 1, "電機"), "B": _seat("B", 1, "資工")}
    studs = [_st(0, "資工", 0.001), _st(1, "資工", 50)]
    wl = {0: [("A", 5.0), ("B", 1.0)], 1: [("B", 1.0)]}
    cfg = NTUTConfig(horizon_days=14, priority_days=7, p_request=0, exo_drop=0, visits_per_day=4, arrival_sigma=0.01)
    out = run_ntut(studs, wl, seats, {0: 0, 1: 0}, {0: 3, 1: 3}, np.random.default_rng(2), cfg)
    assert out.enrolled[0] == ["A"] and out.enrolled[1] == ["B"]
    assert seats["B"].released == 1
    # 加簽上限：名額 1、extra 0.5 → 最多 2 人
    seats = {"C": _seat("C", 1, "資工")}
    studs = [_st(i, "資工", 0.01 * (i + 1)) for i in range(6)]
    wl = {s.sid: [("C", 1.0)] for s in studs}
    cfg = NTUTConfig(horizon_days=14, p_request=1.0, p_approve=1.0, addsign_extra=0.5, exo_drop=0)
    run_ntut(studs, wl, seats, {s.sid: 0 for s in studs}, {s.sid: 3 for s in studs}, np.random.default_rng(3), cfg)
    assert len(seats["C"].enrolled) == 2 and seats["C"].addsigned == 1


def test_no_conflicts_in_full_ntut_sim(courses):
    cfg = SimConfig(scale=0.15, alpha=load_alpha(115, 1))
    _, st, ct = run_once(courses, cfg, 3, return_tables=True)
    assert (ct.enrolled <= (ct.capacity * 1.23).apply(np.ceil)).all()


def test_solver_same_name_required_courses():
    """同一門必修拆成兩個課號（同名）時不可判為無解；但不得再加選同名的其他班。"""
    a = from_raw(_raw("A", 30)); a.name = "物理"; a.mask = mask_from_time({"mon": ["1"]})
    b = from_raw(_raw("B", 30)); b.name = "物理"; b.mask = mask_from_time({"tue": ["1"]})
    c = from_raw(_raw("C", 30)); c.name = "物理"; c.mask = mask_from_time({"wed": ["1"]})
    d = from_raw(_raw("D", 30)); d.name = "化學"; d.mask = mask_from_time({"thu": ["1"]})
    sols = solve([a, b, c, d], {"C": 5.0, "D": 1.0}, 0, 20, must=["A", "B"], k=1)
    assert sols and set(sols[0]["courses"]) == {"A", "B", "D"}


# ---------- 系所排課最佳化 ----------
from backend.timetable.check import evaluate, report
from backend.timetable.data import dept_units, split_blocks
from backend.timetable.optimize import solve_dept


def _c(cid, name, cls, ctype, time, teacher, room, people=30):
    return from_raw({"id": cid, "code": "K" + cid, "name": {"zh": name}, "credit": "3", "courseType": ctype,
                     "class": [{"name": n} for n in cls], "teacher": [{"name": teacher}],
                     "classroom": [{"name": room}], "time": time, "people": str(people)})


def test_split_blocks_lunch_and_evening():
    b = split_blocks({"mon": ["3", "4", "5"], "tue": ["7"]})
    assert [(x.day, x.periods) for x in b] == [("mon", ["3", "4"]), ("mon", ["5"]), ("tue", ["7"])]
    assert split_blocks({"mon": ["A", "B"]}) is None          # 夜間不搬
    assert split_blocks({"mon": ["N"]}) is None


def test_timetable_moves_upper_course_off_lower_required():
    cs = [
        _c("1", "微積分", ["測試一"], "●", {"mon": ["1", "2"]}, "甲", "R1"),
        _c("2", "高等選修", ["測試三"], "★", {"mon": ["1", "2"]}, "乙", "R2"),
        # 乙老師在其他系把整個星期都排滿，只剩 週三 5-6 → 唯一能避開衝堂的位置
        _c("3", "他系課", ["其他二"], "★", {d: ["1", "2", "3", "4", "5", "6", "7", "8", "9"] for d in
                                          ["mon", "tue", "thu", "fri"]} | {"wed": ["1", "2", "3", "4", "7", "8", "9"]}, "乙", "R9"),
    ]
    r = report("測試", cs, "A", 10)
    assert r["status"] == "OPTIMAL"
    assert r["before"]["retake_pairs"] == 1 and r["after"]["retake_pairs"] == 0
    assert r["after"]["teacher_violations"] == 0
    assert r["moves"] and r["moves"][0]["to"] == "三56"
    assert abs(r["model_objective"] - r["checker_objective"]) < 0.05


def test_timetable_scenarios_and_shared_courses():
    cs = [
        _c("1", "物理", ["測試一"], "●", {"tue": ["3", "4"]}, "甲", "R1"),
        _c("2", "專題", ["測試二"], "▲", {"tue": ["3", "4"]}, "乙", "R2"),
        _c("4", "共同課", ["測試三", "其他三"], "★", {"tue": ["3", "4"]}, "丁", "R4"),   # 跨系共用 → 不動
    ]
    units = {u.name: u for u in dept_units("測試", cs)}
    assert units["共同課"].shared and not units["共同課"].movable("B")
    assert not units["物理"].movable("A") and units["物理"].movable("B")    # 一年級必修只有 B 能搬
    assert units["專題"].movable("A")
    a = report("測試", cs, "A", 10)
    assert a["after"]["retake_pairs"] < a["before"]["retake_pairs"]
    assert a["checker_objective"] <= a["before"]["objective"] + 1e-6       # 不會比現況差


def test_timetable_real_dept_no_new_violations(courses):
    r = report("資工", courses, "A", 15)
    assert r["after"]["teacher_violations"] == 0          # 沒有「新增」衝突
    assert r["after"]["room_violations"] == 0
    assert r["after"]["class_required_conflicts"] == 0
    assert r["checker_objective"] <= r["before"]["objective"] + 1e-6
    assert abs(r["model_objective"] - r["checker_objective"]) < 0.1
    assert {c["grade"] for c in r["cohorts"]} == {1, 2, 3, 4}


def test_combined_class_with_different_room_is_not_split():
    """同教師同時段、課名/教室不同的合班（例：本班與外生專班）→ 視為共用場次，不可拆開搬動。"""
    cs = [
        _c("1", "設計創作 (M)", ["測試三"], "★", {"wed": ["3", "4"]}, "甲", "R1"),
        _c("2", "設計創作", ["測試外生三"], "★", {"wed": ["3", "4"]}, "甲", "R2"),
        _c("3", "基礎設計", ["測試一"], "●", {"wed": ["3", "4"]}, "乙", "R3"),
    ]
    cs.append(_c("4", "團隊設計 (V)", ["測試二"], "★", {"fri": ["5", "6"]}, "丙", "R5"))
    cs[-1].teachers = ["丙", "丁", "戊"]                       # 協同教學：本班列多位老師
    cs.append(_c("5", "團隊設計", ["測試外生二"], "★", {"fri": ["5", "6"]}, "丁", "R6"))   # 外生班只列一位
    units = {x.name: x for x in dept_units("測試", cs)}
    assert units["團隊設計 (V)"].shared
    u = units["設計創作 (M)"]
    assert u.shared and not u.movable("B")
    r = report("測試", cs, "B", 10)
    assert r["after"]["teacher_violations"] == 0
    assert not any("設計創作" in m["name"] for m in r["moves"])


def test_existing_overlaps_are_kept_but_no_new_ones():
    """現況已重疊的同班必修（平行班/分流）保留；但搬動時不能製造新的同班必修衝堂。"""
    cs = [
        _c("1", "英語口語", ["測試二"], "▲", {"mon": ["1", "2"]}, "甲", "R1"),
        _c("2", "英語口語", ["測試二"], "▲", {"mon": ["1", "2"]}, "乙", "R2"),      # 平行班：原本就重疊
        _c("3", "寫作", ["測試二"], "▲", {"tue": ["3", "4"]}, "丙", "R3"),
        _c("4", "基礎課", ["測試一"], "●", {"tue": ["3", "4"]}, "丁", "R4"),        # 一年級必修，寫作與它衝堂
    ]
    r = report("測試", cs, "A", 10)
    assert r["after"]["class_required_conflicts"] == 0
    assert r["after"]["retake_pairs"] == 0
    moved = {m["name"]: m["to"] for m in r["moves"]}
    assert "寫作" in moved and "一12" not in moved["寫作"]          # 不能搬到兩個口語班的時段


def test_solver_groups_at_most_one():
    """重修組：同向度的不同博雅課只需選一門。"""
    a = from_raw(_raw("A", 30)); a.name = "博雅甲"; a.mask = mask_from_time({"mon": ["1"]})
    b = from_raw(_raw("B", 30)); b.name = "博雅乙"; b.mask = mask_from_time({"tue": ["1"]})
    c = from_raw(_raw("C", 30)); c.name = "博雅丙"; c.mask = mask_from_time({"wed": ["1"]})
    sols = solve([a, b, c], {"A": 10, "B": 9, "C": 8}, 0, 20, k=1, groups=[["A", "B", "C"]])
    assert sols[0]["courses"] == ["A"]


# ---------- 每日負擔（連續上課、每日總節數） ----------
from backend.domain.load import Balance, load_excess


def test_load_excess_definition():
    b = Balance(max_consec=3, max_daily=6)
    run5 = {f"mon-{p}" for p in ["5", "6", "7", "8", "9"]}               # 連續 5 節 → 超出 2
    assert load_excess(run5, b)["consec_excess"] == 2
    lunch_break = {f"tue-{p}" for p in ["3", "4", "5", "6"]}            # N 空著＝休息：2+2，不超出
    assert load_excess(lunch_break, b)["consec_excess"] == 0
    through_noon = lunch_break | {"tue-N"}                               # 中午也有課 → 連續 5 節
    assert load_excess(through_noon, b)["consec_excess"] == 2
    day8 = {f"wed-{p}" for p in ["1", "2", "3", "4", "6", "7", "8", "9"]}
    e = load_excess(day8, b)
    assert e["daily_excess"] == 2 and e["per_day"]["wed"] == 8 and e["longest_run"]["wed"] == 4


def test_solver_balance_prefers_spread_schedule():
    """兩門同分選修：一門接在必修後面（形成連續 6 節），一門在別天 → 開啟分散後應選別天。"""
    req = from_raw(_raw("R", 30)); req.name = "必修"; req.mask = mask_from_time({"mon": ["1", "2", "3"]})
    a = from_raw(_raw("A", 30)); a.name = "接著上"; a.mask = mask_from_time({"mon": ["4", "N", "5"]})
    b = from_raw(_raw("B", 30)); b.name = "別天上"; b.mask = mask_from_time({"thu": ["3", "4", "N"]})
    scores = {"A": 1.0, "B": 1.0}
    off = solve([req, a, b], scores, 0, 6, must=["R"], k=2)
    on = solve([req, a, b], scores, 0, 6, must=["R"], k=1, balance=Balance())
    assert {s["courses"][-1] for s in off} == {"A", "B"}                   # 不分散：兩者同分
    assert on[0]["courses"] == ["R", "B"] and on[0]["penalty"] == 0


# ---------- 群體採用推薦的模擬 ----------
from backend.recommend.crowd import simulate
from backend.recommend.scoring import build as build_scores, is_boya
from backend.sim.population import all_home_classes


def test_scoring_includes_general_education(courses):
    t = {c.id: c for c in courses}
    scores, must = build_scores(t, all_home_classes(courses), "資工三")
    assert any(is_boya(t[i]) for i in scores)            # 通識博雅課在候選中
    assert all(i not in scores for i in must)            # 必修不重複計分


def test_crowd_pricing_reduces_overload():
    r = simulate(0.5, rounds=3)
    h = r["history"]
    best = h[r["best_round"]]
    assert best["excess_seats"] <= h[0]["excess_seats"]                       # 公布最好的一輪，不會比不分散差
    assert best["excess_seats"] == min(x["excess_seats"] for x in h)
    if r["best_round"] > 0:
        assert r["prices"] and all(v > 0 for v in r["prices"].values())


# ---------- 換教室 ----------
from backend.timetable.rooms import allowed_rooms, building, catalog, is_restricted


def test_room_change_unlocks_better_slot():
    """唯一能避開衝堂的時段（週三 5-6），原教室已被他系課佔用；同棟另一間空著 → 只有允許換教室才解得開。"""
    busy = {d: ["1", "2", "3", "4", "5", "6", "7", "8", "9"] for d in ["mon", "tue", "thu", "fri"]}
    busy["wed"] = ["1", "2", "3", "4", "7", "8", "9"]
    cs = [
        _c("1", "微積分", ["測試一"], "●", {"mon": ["1", "2"]}, "甲", "六教224"),
        _c("2", "高等選修", ["測試三"], "★", {"mon": ["1", "2"]}, "乙", "六教327", people=40),
        _c("3", "他系課", ["其他二"], "★", busy, "乙", "R9"),                          # 乙老師只剩週三 5-6
        _c("4", "他系課二", ["其他三"], "★", {"wed": ["5", "6"]}, "丙", "六教327"),     # 原教室週三 5-6 被佔
        _c("5", "他系課三", ["其他四"], "★", {"fri": ["9"]}, "丁", "六教427"),          # 讓六教427 出現在本學期
    ]
    a = report("測試", cs, "A", 10)
    ar = report("測試", cs, "AR", 10)
    assert a["after"]["retake_pairs"] == 1                     # 只換時段：解不開
    assert ar["after"]["retake_pairs"] == 0                    # 允許換教室：解開
    mv = ar["moves"][0]
    assert mv["to"] == "三56" and building(mv["to_room"]) == "六教" and mv["to_room"] != "六教327"
    for k in ("teacher_violations", "room_violations", "class_required_conflicts"):
        assert ar["after"][k] == 0
    assert ar["after"]["room_rule_violations"] == []
    assert abs(ar["model_objective"] - ar["checker_objective"]) < 0.05


def test_lab_courses_only_use_historical_rooms(courses):
    cat = catalog()
    cur = {r for c in courses for r in c.classrooms}
    n = 0
    for c in courses:
        if len(c.classrooms) == 1 and is_restricted(c.name, c.classrooms[0]):
            rooms = allowed_rooms(c.name, c.code, c.classrooms, c.people, cur)
            assert set(rooms[1:]) <= set(cat["code_rooms"].get(c.code, []))
            n += 1
    assert n > 20


def test_general_courses_stay_in_building_with_capacity(courses):
    cat = catalog()
    cur = {r for c in courses for r in c.classrooms}
    for c in courses[:400]:
        if len(c.classrooms) == 1 and not is_restricted(c.name, c.classrooms[0]):
            for r in allowed_rooms(c.name, c.code, c.classrooms, c.people, cur)[1:]:
                assert building(r) == building(c.classrooms[0]) and r not in cat["lab_rooms"]
                assert cat["capacity"][r] >= c.people


# ---------- 全校聯合 ----------
from backend.timetable.check import school_new_conflicts
from backend.timetable.optimize import solve_units


def test_school_check_ignores_combined_class_moving_together():
    """合班（同師同時段的兩個課號）一起被搬，不是新增衝突；不同場次撞期才是。"""
    cs = [
        _c("1", "專題設計 (M)", ["測試四"], "★", {"fri": ["1", "2"]}, "甲", "R1"),
        _c("2", "專題設計 (V)", ["測試四"], "★", {"fri": ["1", "2"]}, "甲", "R1"),
        _c("3", "別的課", ["其他二"], "★", {"tue": ["3", "4"]}, "甲", "R2"),
    ]
    u = dept_units("測試", cs)[0]
    assert set(u.ids) == {"1", "2"}
    moved = {u.uid: {"tue": ["3", "4"]}}
    r = school_new_conflicts(cs, [u], {u.uid: {"thu": ["5", "6"]}}, {})
    assert r["teacher"] == 0 and r["room"] == 0
    r = school_new_conflicts(cs, [u], moved, {})
    assert r["teacher"] == 2                                  # 兩個課號都和甲老師的週二課撞期


def test_school_joint_model_prevents_cross_dept_conflicts():
    """兩個系都想把同一位老師的課搬到唯一的空檔 → 全校聯合模型只會讓其中一門去。"""
    full = {d: ["1", "2", "3", "4", "5", "6", "7", "8", "9"] for d in ["mon", "tue", "thu", "fri"]}
    full["wed"] = ["1", "2", "3", "4", "7", "8", "9"]
    cs = [
        _c("1", "甲系一年級必修", ["甲系一"], "●", {"mon": ["1", "2"]}, "X", "R1"),
        _c("2", "甲系高年級選修", ["甲系三"], "★", {"mon": ["1", "2"]}, "共同老師", "R2"),
        _c("3", "乙系一年級必修", ["乙系一"], "●", {"tue": ["1", "2"]}, "Y", "R3"),
        _c("4", "乙系高年級選修", ["乙系三"], "★", {"tue": ["1", "2"]}, "共同老師", "R4"),
        _c("5", "他系課", ["丙系二"], "★", {k: [p for p in v if p not in ("1", "2") or k not in ("mon", "tue")] for k, v in full.items()}, "共同老師", "R5"),
    ]
    from backend.timetable.data import dept_units as du
    groups = [("甲系", du("甲系", cs, prefix="甲系:")), ("乙系", du("乙系", cs, prefix="乙系:"))]
    r = solve_units(groups, cs, "A", 10)
    units = [u for _, us in groups for u in us]
    assert school_new_conflicts(cs, units, r["new_time"], r["new_room"])["teacher"] == 0


def test_lns_cannot_return_to_slot_taken_by_other_dept():
    """輪流改善時：甲系的課原本在週一 1-2，全校解已把它搬走、並把乙系同一位老師的課搬進週一 1-2。
    重新最佳化甲系時，回到原時段可以減少搬動扣分，但會撞期 → 不可以回去。"""
    import copy as _copy
    from backend.timetable.data import dept_units as du
    orig = [
        _c("1", "甲系選修", ["甲系三"], "★", {"mon": ["1", "2"]}, "共同老師", "R1"),
        _c("2", "乙系選修", ["乙系三"], "★", {"thu": ["7", "8"]}, "共同老師", "R2"),
    ]
    mod = [_copy.copy(c) for c in orig]
    mod[1].time = {"mon": ["1", "2"]}                       # 乙系的課已被搬進週一 1-2（全校解的狀態）
    units = du("甲系", orig, prefix="甲系:")
    r = solve_units([("甲系", units)], mod, "A", 10, hints={units[0].uid: {"wed": ["5", "6"]}}, orig_courses=orig)
    new = r["new_time"][units[0].uid]
    assert new.get("mon") != ["1", "2"]


def test_elective_cannot_newly_clash_with_own_class_required():
    """唯一能避開重修衝堂的空檔已被本班（測試三）的必修佔用 → 本班選修不可搬去（新增的同班選修×必修衝堂是硬限制）。"""
    full = {d: ["1", "2", "3", "4", "5", "6", "7", "8", "9"] for d in ["mon", "tue", "thu", "fri"]}
    full["wed"] = ["1", "2", "3", "4", "7", "8", "9"]
    cs = [
        _c("1", "微積分", ["測試一"], "●", {"mon": ["1", "2"]}, "甲", "R1"),
        _c("2", "高等選修", ["測試三"], "★", {"mon": ["1", "2"]}, "乙", "R2"),
        _c("3", "三年級必修", ["測試三"], "●", {"wed": ["5", "6"]}, "丙", "R3"),
        _c("4", "他系課", ["其他二"], "★", full, "乙", "R9"),
        _c("5", "他系課二", ["其他四"], "★", full, "丙", "R8"),
    ]
    r = report("測試", cs, "A", 10)
    assert r["after"]["class_required_conflicts"] == 0
    assert r["after"]["same_grade_pairs"] == 0
    assert not any(m["name"] == "高等選修" and m["to"] == "三56" for m in r["moves"])
    assert abs(r["model_objective"] - r["checker_objective"]) < 0.05


def _ee_case():
    full = {d: ["1", "2", "3", "4", "5", "6", "7", "8", "9"] for d in ["mon", "tue", "thu", "fri"]}
    full["wed"] = ["1", "2", "3", "4", "7", "8", "9"]
    return [
        _c("1", "微積分", ["測試一"], "●", {"mon": ["1", "2"]}, "甲", "R1"),
        _c("2", "高等選修", ["測試三"], "★", {"mon": ["1", "2"]}, "乙", "R2"),
        _c("3", "另一門選修", ["測試三"], "★", {"wed": ["5", "6"]}, "丙", "R3"),
        _c("4", "他系課", ["其他二"], "★", full, "乙", "R9"),
        _c("5", "他系課二", ["其他四"], "★", full, "丙", "R8"),
    ]


def test_elective_elective_overlap_is_penalized_and_capped(monkeypatch):
    """唯一空檔被本班另一門選修佔用：同班選修×選修是軟限制（扣 W_EE／組、每班最多 CAP_EE 組）。
    扣分小於重修衝堂的改善 → 會搬去，檢查器計為 1 組、兩邊目標值一致；CAP_EE=0 → 不可搬去；扣分很大 → 不值得搬。"""
    from backend.timetable import optimize
    moved = lambda r: any(m["name"] == "高等選修" and m["to"] == "三56" for m in r["moves"])
    monkeypatch.setattr(optimize, "W_EE", 0.01)
    r = report("測試", _ee_case(), "A", 10)
    assert moved(r) and r["after"]["elective_overlaps_new"] == 1 and r["after"]["class_required_conflicts"] == 0
    assert r["after"]["elective_cap_violations"] == 0
    assert abs(r["model_objective"] - r["checker_objective"]) < 0.05
    monkeypatch.setattr(optimize, "CAP_EE", 0)
    r = report("測試", _ee_case(), "A", 10)
    assert not moved(r) and r["after"]["elective_overlaps_new"] == 0
    monkeypatch.setattr(optimize, "CAP_EE", 1)
    monkeypatch.setattr(optimize, "W_EE", 50.0)
    r = report("測試", _ee_case(), "A", 10)
    assert not moved(r)


def test_keep_option_guarantees_one_free_retake_section():
    """測試三的必修 X 與 Y 都在一12，壓到測試一的微積分 → X 有誘因搬走；X 唯一能去的二12 正好是他班微積分（測試三唯一可修的一班）。
    keep_option=False：X 搬到二12，測試三重修微積分變成 0 班可修；keep_option=True：必須至少留一班 → X 不能去二12。"""
    from backend.timetable.data import dept_units
    from backend.timetable.optimize import option_combos, solve_units
    week = ["1", "2", "3", "4", "5", "6", "7", "8", "9"]
    full = {d: list(week) for d in ["mon", "tue", "wed", "thu", "fri"]}
    full["mon"] = week[2:]
    full["tue"] = week[2:]
    cs = [
        _c("1", "微積分", ["測試一"], "●", {"mon": ["1", "2"]}, "甲", "R1"),
        _c("2", "微積分", ["其他一"], "●", {"tue": ["1", "2"]}, "丁", "R2"),
        _c("3", "三年級必修X", ["測試三"], "●", {"mon": ["1", "2"]}, "乙", "R3"),
        _c("4", "三年級必修Y", ["測試三", "其他三"], "●", {"mon": ["1", "2"]}, "丙", "R4"),
        _c("5", "他系課", ["其他二"], "★", full, "乙", "R9"),
    ]
    combo = [c for c in option_combos(cs) if c[0] == "測試三" and c[2] == "微積分"]
    assert combo and sorted(combo[0][3]) == ["1", "2"]
    for keep, expect_tue in ((False, True), (True, False)):
        groups = [("測試", dept_units("測試", cs, prefix="測試:"))]
        r = solve_units(groups, cs, "A", 10, keep_option=keep)
        x = next(u for _, us in groups for u in us if u.ids == ["3"])
        assert r["status"] in ("OPTIMAL", "FEASIBLE")
        assert (r["new_time"][x.uid].get("tue") == ["1", "2"]) is expect_tue, (keep, r["new_time"][x.uid])


def test_required_edge_period_penalty(monkeypatch):
    """必修排在第 1 節：W_EDGE 夠大時會搬離第 1／9 節，模型與獨立檢查器的目標值一致；W_EDGE=0 時沒有理由搬。"""
    from backend.timetable import optimize
    cs = [
        _c("1", "三年級必修", ["測試三"], "●", {"mon": ["1", "2"]}, "甲", "R1"),
        _c("2", "他系課", ["其他二"], "★", {"tue": ["3", "4"]}, "乙", "R9"),
    ]
    monkeypatch.setattr(optimize, "W_EDGE", 0.0)
    r = report("測試", cs, "B", 10)
    assert not any(m["name"] == "三年級必修" for m in r["moves"])
    monkeypatch.setattr(optimize, "W_EDGE", 1.0)
    r = report("測試", cs, "B", 10)
    mv = [m for m in r["moves"] if m["name"] == "三年級必修"]
    assert mv and "1" not in mv[0]["to"][1:] and "9" not in mv[0]["to"][1:]
    assert r["after"]["required_edge_periods"] == 0 < r["before"]["required_edge_periods"]
    assert abs(r["model_objective"] - r["checker_objective"]) < 0.05


def test_required_edge_hard_rule(monkeypatch):
    """EDGE_HARD：唯一能避開重修衝堂的空檔在第 1 節 → 必修不可搬進去（不新增第 1／9 節的必修），檢查器的新增數為 0。"""
    from backend.timetable import optimize
    week = ["1", "2", "3", "4", "5", "6", "7", "8", "9"]
    full = {d: list(week) for d in ["mon", "tue", "wed", "thu", "fri"]}
    full["tue"] = ["3", "4", "5", "6", "7", "8", "9"]          # 只有二12 空著
    cs = [
        _c("1", "微積分", ["測試一"], "●", {"mon": ["3", "4"]}, "甲", "R1"),
        _c("2", "三年級必修", ["測試三"], "●", {"mon": ["3", "4"]}, "乙", "R2"),
        _c("3", "他系課", ["其他二"], "★", {k: [p for p in v if not (k == "mon" and p in "34")] for k, v in full.items()}, "乙", "R9"),
    ]
    moved = lambda r: [m for m in r["moves"] if m["name"] == "三年級必修"]
    monkeypatch.setattr(optimize, "EDGE_HARD", False)
    r = report("測試", cs, "A", 10)
    assert moved(r) and moved(r)[0]["to"] == "二12" and r["after"]["required_edge_added"] == 1
    monkeypatch.setattr(optimize, "EDGE_HARD", True)
    r = report("測試", cs, "A", 10)
    assert not moved(r) and r["after"]["required_edge_added"] == 0
