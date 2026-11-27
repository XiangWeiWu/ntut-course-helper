import { test } from "node:test";
import assert from "node:assert/strict";
import { applyMoves, parseTime } from "../src/classgrid.ts";

test("解析時間文字：多天、多節次、N 與 A-D", () => {
  assert.deepEqual(parseTime("一34 三5"), { mon: ["3", "4"], wed: ["5"] });
  assert.deepEqual(parseTime("二567"), { tue: ["5", "6", "7"] });
  assert.deepEqual(parseTime("一1234N5 六ABCD"), { mon: ["1", "2", "3", "4", "N", "5"], sat: ["A", "B", "C", "D"] });
  assert.deepEqual(parseTime(""), {});
});

const courses = [
  { id: "1", name: "甲", time: { mon: ["1", "2"] } },
  { id: "2", name: "乙", time: { tue: ["3"] } },
];

test("套用搬動：只改被搬動的課，其他維持原樣", () => {
  const { before, after } = applyMoves(courses, [{ ids: ["1", "9"], to: "三56 五9", to_room: "六教101", time_changed: true }]);
  assert.deepEqual(before[0].time, { mon: ["1", "2"] });
  assert.deepEqual(after[0].time, { wed: ["5", "6"], fri: ["9"] });
  assert.ok(after[0].moved && after[0].room === "六教101");
  assert.deepEqual(after[1].time, { tue: ["3"] });
  assert.equal(after[1].moved, false);
});

test("time_changed 為 false 時不改時間", () => {
  const { after } = applyMoves(courses, [{ ids: ["2"], to: "一1", time_changed: false }]);
  assert.deepEqual(after[1].time, { tue: ["3"] });
  assert.equal(after[1].moved, false);
});
