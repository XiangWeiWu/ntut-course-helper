import { test } from "node:test";
import assert from "node:assert/strict";
import { retakeOptions } from "../src/retakeimpact.ts";

const req = [{ id: "R1", name: "本班必修", time: { mon: ["3", "4"] } }];
const sections = [
  { id: "S1", name: "微積分", time: { mon: ["4"] } },   // 與必修衝堂
  { id: "S2", name: "微積分", time: { tue: ["1"] } },   // 可修
];

test("現況：一班衝堂、一班可修", () => {
  assert.deepEqual(retakeOptions([{ name: "微積分", sections }], req, []), [{ name: "微積分", total: 2, free: 1, moved: 0 }]);
});

test("重修班被搬離衝堂時段 → 可修班數增加", () => {
  const r = retakeOptions([{ name: "微積分", sections }], req, [{ ids: ["S1"], to: "五34" }]);
  assert.deepEqual(r, [{ name: "微積分", total: 2, free: 2, moved: 1 }]);
});

test("本班必修被搬到重修班的時段 → 可修班數減少", () => {
  const r = retakeOptions([{ name: "微積分", sections }], req, [{ ids: ["R1"], to: "二12" }]);
  assert.deepEqual(r, [{ name: "微積分", total: 2, free: 1, moved: 0 }]);
  const r2 = retakeOptions([{ name: "微積分", sections }], req, [{ ids: ["R1"], to: "三12" }]);
  assert.equal(r2[0].free, 2);
});

test("只換教室（time_changed=false）不改時間；本班必修本身不算候選班", () => {
  const r = retakeOptions([{ name: "微積分", sections: [...sections, req[0]] }], req, [{ ids: ["S1"], to: "五34", time_changed: false, to_room: "X" }]);
  assert.deepEqual(r, [{ name: "微積分", total: 2, free: 1, moved: 1 }]);
});

test("一筆搬動含多個課號時全部套用", () => {
  const r = retakeOptions([{ name: "微積分", sections }], req, [{ ids: ["S1", "S9"], to: "六12" }]);
  assert.equal(r[0].free, 2);
});
