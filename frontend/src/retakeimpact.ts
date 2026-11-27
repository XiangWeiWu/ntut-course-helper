// 畢業規劃：若系上採用全校排課方案，本學期每門重修還有幾個班「不與本班必修衝堂」（純函式，無 DOM 依賴）
import { applyMoves, type MoveLike, type TimeMap } from "./classgrid.ts";

type C = { id: string; name: string; time: TimeMap };
const slots = (t: TimeMap) => Object.entries(t).flatMap(([d, ps]) => ps.map((p) => `${d}-${p}`));

/** 回傳每門重修 { name, total, free, moved }：free＝不與 required（本班必修）衝堂的班數；
 *  搬動同時套用到重修班與本班必修（兩邊都可能被方案搬動）；moved＝候選班中被搬動的班數。 */
export function retakeOptions(retakes: { name: string; sections: C[] }[], required: C[], moves: MoveLike[]) {
  const all = [...required, ...retakes.flatMap((r) => r.sections)];
  const after = new Map(applyMoves(all, moves).after.map((g) => [g.id, g]));
  const reqIds = new Set(required.map((c) => c.id));
  const req = new Set(required.flatMap((c) => slots(after.get(c.id)!.time)));
  return retakes.map((r) => {
    const secs = r.sections.filter((c) => !reqIds.has(c.id));
    return { name: r.name, total: secs.length,
             free: secs.filter((c) => !slots(after.get(c.id)!.time).some((k) => req.has(k))).length,
             moved: secs.filter((c) => after.get(c.id)!.moved).length };
  });
}
