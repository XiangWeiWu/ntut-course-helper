/**
 * 學生端畢業規劃（純計算，不依賴瀏覽器，可用 node 測試）。
 *
 * 依據：該屆（入學年）課程標準。已用資料查證：標準中列出的必修（○△●▲）學分加總
 * 恰等於各必修類別要求（例：資工系 115 屆 校訂共同必修 28、校訂專業必修 64），
 * 因此「必修」以逐門課程追蹤；選修（專業選修、跨域及自由選修）以學分數追蹤。
 *
 * 規則（假設，畫面上會標示）：
 * - 本學期（currentYear 學年第 currentSem 學期，取自 meta）；第 g 年級＝currentYear−入學年+1。
 * - 被當的必修只在「與課程標準相同的學期別」（上或下學期）開課 → 排在剩餘學期中最早的同學期別。
 * - 專業選修超出要求的學分，可算入跨域及自由選修。
 * - 選修學分平均分配到剩餘學期。
 * - 每學期學分依《學生選課辦法》第二條（寫死）：上限 25；下限 一般生 大一～大三 16、大四 9；
 *   外國學生 12；身心障礙、運動績優、技優保送／甄審入學生 6。
 *   第三條：前學期成績前 20%（雙主修前 40%）經核可得加修，至多 31 學分 → 可超修最多 6 學分。
 *   超過 25 的學期標示「需申請超修」；低於下限時自動補選修到下限。
 * - 第四條「全學年之課程，必須按照課程先後序修習」：同一學年上→下的系列課（(一)→(二)、上下學期同名課），
 *   下學期那門必須排在上學期那門（含重修）之後；因此被延後時提醒可能延畢。
 */
import { series } from "./prereq.ts";
import { norm } from "./rules.ts";

export const MAX_CREDITS = 25;
export const MAX_OVERLOAD = 6;                         // 第三條：加修至多 31 學分
export type Status = "general" | "foreign" | "special";
export const STATUS_LABEL: Record<Status, string> = { general: "一般生", foreign: "外國學生（下限 12）", special: "身障／運動績優／技優生（下限 6）" };
export const minCredits = (grade: number, status: Status = "general") =>
  status === "foreign" ? 12 : status === "special" ? 6 : grade >= 4 ? 9 : 16;
export type StdCourse = { year: string; sem: string; type: string; name: string; credit: string };
export type Std = { credits: Record<string, string>; courses: StdCourse[] };

export const REQUIRED = ["○", "△", "●", "▲"];
export const CAT: Record<string, string> = {
  "○": "部訂共同必修學分", "△": "校訂共同必修學分", "☆": "共同選修學分",
  "●": "部訂專業必修學分", "▲": "校訂專業必修學分", "★": "專業選修學分",
};
const PRO = "專業選修學分";
const FREE = "跨域及自由選修學分";
const TOTAL = "最低畢業學分數";

export type Item = StdCourse & { key: string; credits: number };
export type Term = { year: number; sem: number; label: string };
export type Inputs = { cohort: number; currentYear: number; currentSem: number; failed: Set<string>;
  proEarned: number; freeEarned: number; overload: number; status?: Status };
export type SemPlan = { term: Term; grade: number; required: Item[]; retakes: Item[]; requiredCredits: number;
  electiveCredits: number; total: number; min: number; max: number;
  over: boolean;        // 光必修＋重修就超過 上限＋可超修 → 不可行
  overload: boolean;    // 合計超過 25，需申請超修
  topUp: number;        // 為了達到最低學分而多補的選修學分
};
export type Plan = {
  grade: number; past: Item[]; categories: { name: string; need: number; earned: number; remaining: number }[];
  semesters: SemPlan[]; electiveNeeded: number; electiveCapacity: number; onTime: boolean;
  totalNeed: number; totalEarned: number; warnings: string[];
};

export const requiredItems = (std: Std): Item[] =>
  std.courses.map((c, i) => ({ ...c, key: `${c.year}-${c.sem}-${i}`, credits: parseFloat(c.credit) || 0 }))
    .filter((c) => REQUIRED.includes(c.type));

export const gradeOf = (cohort: number, currentYear: number) => currentYear - cohort + 1;

/** 從本學期到大四下的剩餘學期 */
export function remainingTerms(grade: number, currentYear: number, currentSem: number): Term[] {
  const out: Term[] = [];
  for (let g = grade; g <= 4; g++) {
    for (const sem of [1, 2]) {
      if (g === grade && sem < currentSem) continue;
      const year = currentYear + (g - grade);
      out.push({ year, sem, label: `${year}-${sem}（大${"一二三四"[g - 1]}${sem === 1 ? "上" : "下"}）` });
    }
  }
  return out;
}

/** 依正常進度估計已修選修學分（使用者可改成實際值） */
export function estimateElectives(std: Std, grade: number, currentSem: number) {
  const done = (grade - 1) * 2 + (currentSem - 1);
  const f = Math.min(done / 8, 1);
  return { pro: Math.round((parseFloat(std.credits[PRO] ?? "0") || 0) * f),
           free: Math.round((parseFloat(std.credits[FREE] ?? "0") || 0) * f) };
}

export function plan(std: Std, x: Inputs): Plan {
  const grade = gradeOf(x.cohort, x.currentYear);
  const items = requiredItems(std);
  const isPast = (c: Item) => +c.year < grade || (+c.year === grade && +c.sem < x.currentSem);
  const past = items.filter(isPast);
  const terms = remainingTerms(grade, x.currentYear, x.currentSem);
  const warnings: string[] = [];
  if (grade < 1 || grade > 4) warnings.push(`入學年 ${x.cohort} 在 ${x.currentYear} 學年不是一到四年級（第 ${grade} 年），以下結果僅供參考。`);

  // 各學期：標準排定的必修＋重修
  const sems: SemPlan[] = terms.map((t) => {
    const g = grade + (t.year - x.currentYear);
    const required = items.filter((c) => +c.year === g && +c.sem === t.sem);
    return { term: t, grade: g, required, retakes: [], requiredCredits: 0, electiveCredits: 0, total: 0,
      min: minCredits(g, x.status), max: MAX_CREDITS + Math.min(Math.max(x.overload, 0), MAX_OVERLOAD),
      over: false, overload: false, topUp: 0 };
  });
  for (const c of past.filter((c) => x.failed.has(c.key))) {
    const s = sems.find((s) => s.term.sem === +c.sem);
    if (s) s.retakes.push(c);
    else warnings.push(`「${c.name}」（標準排在${+c.sem === 1 ? "上" : "下"}學期）在剩餘學期中沒有同學期別可重修，可能需要延畢或請系上加開。`);
  }
  enforceYearOrder(items, sems, past, x.failed, warnings);
  for (const s of sems) s.requiredCredits = [...s.required, ...s.retakes].reduce((a, c) => a + c.credits, 0);

  // 學分進度
  const need = (k: string) => parseFloat(std.credits[k] ?? "0") || 0;
  const passedReq = past.filter((c) => !x.failed.has(c.key));
  const categories = Object.entries(CAT).filter(([t]) => REQUIRED.includes(t)).map(([t, name]) => {
    const earned = passedReq.filter((c) => c.type === t).reduce((a, c) => a + c.credits, 0);
    return { name, need: need(name), earned, remaining: Math.max(0, need(name) - earned) };
  }).filter((c) => c.need > 0 || c.earned > 0);
  const proNeed = need(PRO), freeNeed = need(FREE);
  const proRemain = Math.max(0, proNeed - x.proEarned);
  const freeRemain = Math.max(0, freeNeed - x.freeEarned - Math.max(0, x.proEarned - proNeed));
  categories.push({ name: PRO, need: proNeed, earned: x.proEarned, remaining: proRemain });
  if (freeNeed) categories.push({ name: `${FREE}（含專選超出部分）`, need: freeNeed,
    earned: x.freeEarned + Math.max(0, x.proEarned - proNeed), remaining: freeRemain });
  const totalNeed = need(TOTAL);
  const totalEarned = passedReq.reduce((a, c) => a + c.credits, 0) + x.proEarned + x.freeEarned;
  const reqRemaining = sems.reduce((a, s) => a + s.requiredCredits, 0);
  const electiveNeeded = Math.max(proRemain + freeRemain, totalNeed - totalEarned - reqRemaining, 0);

  // 選修平均分配（注水法）：每學期最多填到上限
  let left = electiveNeeded;
  const cap = sems.map((s) => Math.max(0, s.max - s.requiredCredits));
  const electiveCapacity = cap.reduce((a, b) => a + b, 0);
  const alloc = sems.map(() => 0);
  while (left > 1e-9) {
    const open = cap.map((c, i) => (c - alloc[i] > 1e-9 ? i : -1)).filter((i) => i >= 0);
    if (!open.length) break;
    const share = Math.max(1, Math.ceil(left / open.length));
    for (const i of open) {
      const add = Math.min(share, cap[i] - alloc[i], left);
      alloc[i] += add; left -= add;
      if (left <= 1e-9) break;
    }
  }
  sems.forEach((s, i) => {
    s.topUp = Math.max(0, s.min - s.requiredCredits - alloc[i]);
    s.electiveCredits = alloc[i] + s.topUp;
    s.total = s.requiredCredits + s.electiveCredits;
    s.over = s.requiredCredits > s.max;
    s.overload = s.total > MAX_CREDITS;
    if (s.over) warnings.push(`${s.term.label} 光必修與重修就有 ${s.requiredCredits} 學分，超過上限 ${MAX_CREDITS}${x.overload ? `＋超修 ${x.overload}` : ""}，需延後部分課程。`);
    else if (s.overload) warnings.push(`${s.term.label} 合計 ${s.total} 學分，超過 ${MAX_CREDITS}，需申請超修。`);
  });
  const onTime = left <= 1e-9 && !sems.some((s) => s.over) && !warnings.some((w) => w.includes("沒有同學期別") || w.includes("可能需要延畢"));
  if (left > 1e-9) warnings.push(`剩餘學期的可用學分不足，還差約 ${Math.ceil(left)} 學分 → 依學分上限可能需要延畢（可考慮暑修、超修）。`);
  return { grade, past, categories, semesters: sems, electiveNeeded, electiveCapacity, onTime, totalNeed, totalEarned, warnings };
}

/** 同一學年上→下的「全學年課程」配對：(一)→(二) 或上下學期同名必修。 */
export function yearPairs(items: Item[]): [Item, Item][] {
  const out: [Item, Item][] = [];
  for (const a of items) for (const b of items) {
    if (a.year !== b.year || a.sem !== "1" || b.sem !== "2") continue;
    const sa = series(a.name), sb = series(b.name);
    const same = norm(a.name) === norm(b.name) && !/^體育|向度/.test(a.name);
    if (same || (sa && sb && sa[0] === sb[0] && sb[1] === sa[1] + 1)) out.push([a, b]);
  }
  return out;
}

/** 第四條：全學年課程須依先後序修習。下學期那門若排在上學期那門（或其重修）之前或同時，往後延到下一個同學期別。 */
function enforceYearOrder(items: Item[], sems: SemPlan[], past: Item[], failed: Set<string>, warnings: string[]) {
  const pairs = yearPairs(items);
  const pastKeys = new Set(past.map((c) => c.key));
  for (const [a, b] of pairs) {
    if (failed.has(a.key) && pastKeys.has(b.key) && !failed.has(b.key))
      warnings.push(`「${a.name}」（上學期）未通過，但「${b.name}」（下學期）標為已通過；依選課辦法第四條全學年課程須依序修習，請向系上確認是否承認。`);
  }
  const where = (k: string) => sems.findIndex((s) => s.required.some((c) => c.key === k) || s.retakes.some((c) => c.key === k));
  for (let round = 0; round < 10; round++) {
    let changed = false;
    for (const [a, b] of pairs) {
      const ia = where(a.key), ib = where(b.key);
      if (ia < 0 || ib < 0 || ib > ia) continue;              // 不需修或順序已正確
      const target = sems.findIndex((s, i) => i > ia && s.term.sem === 2);
      const from = sems[ib];
      from.required = from.required.filter((c) => c.key !== b.key);
      from.retakes = from.retakes.filter((c) => c.key !== b.key);
      if (target < 0) {
        warnings.push(`依選課辦法第四條，「${b.name}」須在「${a.name}」之後修習，但剩餘學期中排不下 → 可能需要延畢。`);
      } else {
        sems[target].retakes.push(b);
        warnings.push(`依選課辦法第四條，「${b.name}」須在「${a.name}」之後修習，延到 ${sems[target].term.label}。`);
      }
      changed = true;
    }
    if (!changed) break;
  }
}
