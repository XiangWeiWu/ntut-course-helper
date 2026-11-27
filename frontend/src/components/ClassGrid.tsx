import { DAYS, DAY_ZH, PERIODS } from "../api";
import type { GridCourse } from "../classgrid";

export default function ClassGrid({ courses }: { courses: GridCourse[] }) {
  const days = DAYS.filter((d) => d !== "sun" && (d !== "sat" || courses.some((c) => c.time.sat?.length)));
  const used = PERIODS.filter((p) => "123456789".includes(p) || courses.some((c) => days.some((d) => c.time[d]?.includes(p))));
  return (
    <div className="scroll">
      <table className="tt">
        <thead><tr><th style={{ width: 34 }}>節</th>{days.map((d) => <th key={d}>{DAY_ZH[d]}</th>)}</tr></thead>
        <tbody>{used.map((p) => <tr key={p}><th>{p}</th>
          {days.map((d) => {
            const cs = courses.filter((c) => c.time[d]?.includes(p));
            return <td key={d} className={cs.length > 1 ? "conflict" : cs.length ? "filled" : ""} title={cs.map((c) => c.name).join(" / ")}>
              {cs.map((c) => <div key={c.id} style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
                ...(c.moved ? { fontWeight: 700, borderLeft: "3px solid var(--critical)", paddingLeft: 3 } : {}) }}>
                {c.name}{c.moved && c.room ? <span className="muted"> @{c.room}</span> : null}
              </div>)}
            </td>;
          })}</tr>)}
        </tbody>
      </table>
    </div>
  );
}
