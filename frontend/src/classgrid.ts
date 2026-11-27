// 班級課表：搬動前 vs 搬動後（純函式，無 DOM 依賴）
export type TimeMap = Record<string, string[]>;
export type MoveLike = { ids: string[]; to: string; to_room?: string | null; time_changed?: boolean };
export type GridCourse = { id: string; name: string; time: TimeMap; moved: boolean; room?: string | null };
type CourseLike = { id: string; name: string; time: TimeMap };

const DAY_KEY: Record<string, string> = { 一: "mon", 二: "tue", 三: "wed", 四: "thu", 五: "fri", 六: "sat", 日: "sun" };

/** "一34 三5" → { mon:["3","4"], wed:["5"] }；每個星期字後面連續的節次字元（1-9、N、A-D）都屬於該天。 */
export function parseTime(text: string): TimeMap {
  const out: TimeMap = {};
  let day: string | null = null;
  for (const ch of text ?? "") {
    if (DAY_KEY[ch]) { day = DAY_KEY[ch]; out[day] ??= []; }
    else if (day && /[1-9NA-D]/.test(ch)) { if (!out[day].includes(ch)) out[day].push(ch); }
    else if (/\s/.test(ch)) day = null;
  }
  return out;
}

/** 套用建議搬動：回傳該班的搬動前、搬動後兩份課表。time_changed === false 的搬動不改時間（但仍可換教室）。 */
export function applyMoves(courses: CourseLike[], moves: MoveLike[]): { before: GridCourse[]; after: GridCourse[] } {
  const byId = new Map<string, MoveLike>();
  for (const m of moves) for (const id of m.ids) byId.set(id, m);
  const before = courses.map((c) => ({ id: c.id, name: c.name, time: c.time, moved: false }));
  const after = courses.map((c) => {
    const m = byId.get(c.id);
    if (!m) return { id: c.id, name: c.name, time: c.time, moved: false };
    const timeMoved = m.time_changed !== false;
    return { id: c.id, name: c.name, time: timeMoved ? parseTime(m.to) : c.time, moved: timeMoved || !!m.to_room, room: m.to_room ?? null };
  });
  return { before, after };
}
