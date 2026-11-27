import json

from backend.timetable.teacher_index import build_index, merge_moves, search


def mv(ids, name, teachers, **kw):
    return {"ids": ids, "name": name, "teachers": teachers, "rooms": [], "grade": 3, "required": True,
            "from": "一234", "to": "二234", "to_room": None, "time_changed": True, **kw}


def test_dedupe_and_search(tmp_path):
    shared = mv(["361887"], "決策分析", ["梁曉帆"], classes=["工管三甲", "工管三乙"])
    (tmp_path / "工管_A.json").write_text(json.dumps({"dept": "工管", "scenario": "A", "moves": [shared]}), encoding="utf-8")
    (tmp_path / "資工_A.json").write_text(json.dumps({"dept": "資工", "scenario": "A",
        "moves": [shared, mv(["1"], "資料結構", ["王 小明", "梁曉帆"])]}), encoding="utf-8")
    (tmp_path / "資工_B.json").write_text(json.dumps({"dept": "資工", "scenario": "B", "moves": [mv(["9"], "X", ["梁曉帆"])]}), encoding="utf-8")
    (tmp_path / "summary.json").write_text("[]", encoding="utf-8")
    idx = build_index(tmp_path, "A")
    res = search(idx, "梁曉")
    assert sorted(m["name"] for m in res) == ["決策分析", "資料結構"]
    ds = next(m for m in res if m["name"] == "決策分析")
    assert sorted(ds["depts"]) == ["工管", "資工"] and ds["classes"] == ["工管三甲", "工管三乙"]
    assert [m["name"] for m in search(idx, "王小明")] == ["資料結構"]   # 忽略空白
    assert search(idx, "") == [] and search(idx, "不存在") == []
    assert [m["name"] for m in search(build_index(tmp_path, "B"), "梁")] == ["X"]


def test_merge_moves_includes_courses_without_teacher(tmp_path):
    """畢業規劃的「若採用方案」用全校搬動清單：合開只算一次，沒有老師的課也要在內（老師索引會漏掉它們）。"""
    shared = mv(["361887"], "決策分析", ["梁曉帆"])
    (tmp_path / "工管_A.json").write_text(json.dumps({"dept": "工管", "scenario": "A",
        "moves": [shared, mv(["7"], "專題", [])]}), encoding="utf-8")
    (tmp_path / "資工_A.json").write_text(json.dumps({"dept": "資工", "scenario": "A", "moves": [shared]}), encoding="utf-8")
    ms = merge_moves(tmp_path, "A")
    assert sorted(m["name"] for m in ms) == ["專題", "決策分析"]
    assert all("專題" != m["name"] for v in build_index(tmp_path, "A").values() for m in v)
