import { useEffect, useMemo, useState } from "react";
import { get } from "../api";

type Stat = { mean: number; min: number; max: number; se?: number | null };
type Scen = Record<string, Stat> & { diff?: Record<string, Stat> };
type Rate = { needs: number; feasible: number; success: number };
type TraceCell = { result: string; got: string | null; free_sections: number; free_full: string[] };
type Trace = { sid: number; class: string; course: string; sections: number; by_scenario: Record<string, TraceCell> };
type TT = { seeds: number; base_p: number; capacity: string; students: number; retake_students: number; retake_needs: number;
  scenarios: Record<string, Scen>; by_dept: Record<string, Record<string, Rate>>; by_class: Record<string, Record<string, Rate>>; traces: Trace[] };
type Cand = { id: string; 課名: string; 開課: string; 時間: string; 學分: number; 英語授課: boolean };
type LStudent = { sid: number; profile: Record<string, any>; candidates: Cand[]; people: Record<string, number>;
  ranks: Record<string, string[]>; reasons: Record<string, string> };
type Boot = { mean: number; ci95: [number, number] };
type LLM = { students: LStudent[]; scores: any[]; agreement: Record<string, Boot | number>; population?: any; time_pref?: any };

const SC = ["現況", "A", "B", "AR", "BR"];
const SC_NAME: Record<string, string> = { 現況: "現況", A: "A 少改動", B: "B 大改動", AR: "AR 少改動＋換教室", BR: "BR 大改動＋換教室" };
const pct = (x: number) => `${(x * 100).toFixed(1)}%`;
const pp = (x: number) => `${x >= 0 ? "+" : ""}${(x * 100).toFixed(1)}`;
const MODELS = ["RUM", "haiku", "haiku_2", "sonnet", "sonnet_2"];
const MODEL_NAME: Record<string, string> = { RUM: "隨機效用模型", haiku: "Haiku ①", haiku_2: "Haiku ②", sonnet: "Sonnet ①", sonnet_2: "Sonnet ②" };

export default function Agents() {
  const [tt, setTt] = useState<TT | null>(null);
  const [llm, setLlm] = useState<LLM | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    get<TT>("/api/agents/timetable").then(setTt).catch((e) => setErr(String(e.message ?? e)));
    get<LLM>("/api/agents/llm").then(setLlm).catch(() => setLlm(null));
  }, []);
  return (
    <div style={{ display: "grid", gap: 16 }}>
      <section className="card">
        <h2>代理人模擬：各排課方案下，學生實際選不選得到課</h2>
        <p className="note">
          排課最佳化的「重修衝堂分數」是代理指標（數衝堂的課程組合）。這裡改用選課模擬直接看結果：每位模擬學生依自己的偏好
          （隨機效用模型，課程吸引力以歷年選課人數校準）在北科兩週選課制度下選課；2 年級以上的學生依「重修風險」抽樣需要重修的低年級必修
          （<b>假設</b>：沒有不及格資料，以退選率代理）。各方案用<b>同一批學生、同樣的重修需求</b>，差異只來自課表。
        </p>
        {err && <p className="err">{err}</p>}
        {!tt && !err && <p className="muted">載入中…</p>}
        {tt && <TimetablePart tt={tt} />}
      </section>
      {llm?.time_pref && <TimePrefPart tp={llm.time_pref} />}
      {llm?.population && <PopulationPart pop={llm.population} />}
      {llm && <LLMPart llm={llm} />}
    </div>
  );
}

function TimetablePart({ tt }: { tt: TT }) {
  const [sc, setSc] = useState("A");
  const [dept, setDept] = useState("");
  const S = tt.scenarios;
  const rows: [string, string, (x: number) => string][] = [
    ["retake_feasible_rate", "重修可排入（課表上至少一班不與本班必修衝堂）", pct],
    ["retake_success_rate", "重修實際選上（含名額競爭）", pct],
    ["retake_success_given_feasible", "可排入者中選上的比例", pct],
    ["retake_students_all_ok", "所有重修都選上的學生", pct],
    ["required_early_periods_mean", "必修在第 1 節（節／人）", (x) => x.toFixed(2)],
    ["required_evening_periods_mean", "必修在晚間 A–D（節／人）", (x) => x.toFixed(2)],
    ["required_p9_periods_mean", "必修在第 9 節（節／人）", (x) => x.toFixed(2)],
    ["days_on_campus_mean", "到校天數（天／人）", (x) => x.toFixed(2)],
  ];
  const depts = Object.keys(tt.by_dept["現況"] ?? {}).sort();
  const deptRows = depts.map((d) => ({ d, now: tt.by_dept["現況"][d], x: tt.by_dept[sc]?.[d] }))
    .filter((r) => r.now && r.x && r.now.needs >= 3)
    .sort((a, b) => (b.x!.success - b.now.success) - (a.x!.success - a.now.success));
  const classRows = dept ? Object.entries(tt.by_class["現況"] ?? {}).filter(([k]) => k.startsWith(dept)).map(([k, now]) => ({ k, now, x: tt.by_class[sc]?.[k] })) : [];
  return <>
    <div className="row">
      <span className="stat"><div className="v">{tt.students.toLocaleString()}</div><div className="k">模擬學生（大學部本班）</div></span>
      <span className="stat"><div className="v">{Math.round(tt.retake_students).toLocaleString()}</div><div className="k">需要重修的學生（平均每次）</div></span>
      <span className="stat"><div className="v">{Math.round(tt.retake_needs).toLocaleString()}</div><div className="k">重修需求（門次）</div></span>
      <span className="stat"><div className="v">{tt.seeds}</div><div className="k">獨立重複次數（seed）</div></span>
    </div>
    <h3>各方案比較（{tt.seeds} 次平均；括號為與現況的成對差範圍，單位：百分點）</h3>
    <div className="scroll"><table>
      <thead><tr><th>指標</th>{SC.map((s) => <th key={s} className="num">{SC_NAME[s]}</th>)}</tr></thead>
      <tbody>{rows.map(([k, label, f]) => <tr key={k}><td>{label}</td>{SC.map((s) => {
        const d = S[s].diff?.[k];
        return <td key={s} className="num">{f(S[s][k].mean)}{d && k.endsWith("rate") || d && k === "retake_students_all_ok"
          ? <div className="muted">（{pp(d!.min)}～{pp(d!.max)}）</div> : null}</td>;
      })}</tr>)}</tbody>
    </table></div>
    <p className="muted">
      抽樣誤差：重修選上率的標準誤約 {((S["A"].retake_success_rate.se ?? 0) * 100).toFixed(1)} 個百分點；與現況的成對差在 {tt.seeds} 次中全部為正。
      名額假設：該班名額扣掉模擬中預排的本班人數（可加簽）；約 18% 的重修班估計已無剩餘名額（多為推估上限），因此「名額已滿」的比例不確定。
    </p>

    <h3>各系重修選上率</h3>
    <div className="row">
      <span className="muted">方案</span>
      {SC.slice(1).map((s) => <button key={s} className={`btn ${sc === s ? "primary" : ""}`} onClick={() => setSc(s)}>{SC_NAME[s]}</button>)}
      <label className="muted">看某系各班 <select value={dept} onChange={(e) => setDept(e.target.value)}>
        <option value="">（不選）</option>{depts.map((d) => <option key={d} value={d}>{d}</option>)}
      </select></label>
    </div>
    <div className="scroll list"><table>
      <thead><tr><th>系所</th><th className="num">重修需求（門次）</th><th className="num">可排入 現況→{sc}</th><th className="num">選上 現況→{sc}</th><th className="num">改變</th></tr></thead>
      <tbody>{deptRows.map(({ d, now, x }) => <tr key={d} style={d === dept ? { fontWeight: 600 } : undefined}>
        <td>{d}</td><td className="num">{now.needs.toFixed(0)}</td>
        <td className="num">{pct(now.feasible)} → {pct(x!.feasible)}</td>
        <td className="num">{pct(now.success)} → {pct(x!.success)}</td>
        <td className={`num ${x!.success > now.success ? "good" : x!.success < now.success ? "warn" : ""}`}>{pp(x!.success - now.success)}</td>
      </tr>)}</tbody>
    </table></div>
    {dept && <div className="scroll"><table>
      <thead><tr><th>{dept} 各班</th><th className="num">重修需求</th><th className="num">可排入 現況→{sc}</th><th className="num">選上 現況→{sc}</th></tr></thead>
      <tbody>{classRows.map(({ k, now, x }) => <tr key={k}><td>{k}</td><td className="num">{now.needs.toFixed(1)}</td>
        <td className="num">{pct(now.feasible)} → {x ? pct(x.feasible) : "—"}</td><td className="num">{pct(now.success)} → {x ? pct(x.success) : "—"}</td></tr>)}</tbody>
    </table></div>}

    <h3>逐人追蹤（隨機取樣 {new Set(tt.traces.map((t) => t.sid)).size} 位需要重修的模擬學生，第一次模擬）</h3>
    <div className="scroll list"><table>
      <thead><tr><th>學生</th><th>重修課</th>{SC.map((s) => <th key={s}>{SC_NAME[s]}</th>)}</tr></thead>
      <tbody>{tt.traces.map((t) => <tr key={`${t.sid}-${t.course}`}>
        <td>#{t.sid} {t.class}</td><td>{t.course}<div className="muted">全校 {t.sections} 班</div></td>
        {SC.map((s) => { const c = t.by_scenario[s]; if (!c) return <td key={s}>—</td>;
          return <td key={s} className={c.result === "選上" ? "good" : "warn"}>{c.result}
            <div className="muted">{c.got ?? (c.free_sections ? `不衝堂 ${c.free_sections} 班：${c.free_full.join("、")}（已選/名額）` : "")}</div></td>; })}
      </tr>)}</tbody>
    </table></div>
    <p className="muted">
      「已選/名額」的名額＝該班推估名額扣掉模擬中預排的本班學生（重修生能用的空位）；0 表示推估名額已被本班學生占滿，
      只有加簽（上限為名額的 1.23 倍）才進得去。名額多為推估值，這一欄的「名額已滿」請當作可能的瓶頸，而非定論。
    </p>
  </>;
}

function LLMPart({ llm }: { llm: LLM }) {
  const [sid, setSid] = useState(llm.students[0]?.sid);
  const st = llm.students.find((s) => s.sid === sid) ?? llm.students[0];
  const ag = llm.agreement;
  const rankOf = useMemo(() => {
    const m: Record<string, Record<string, number>> = {};
    for (const k of MODELS) { m[k] = {}; (st?.ranks[k] ?? []).forEach((id, i) => { m[k][id] = i + 1; }); }
    return m;
  }, [st]);
  const sc = (name: string) => llm.scores.find((s) => s.model === name);
  const SROWS: [string, (s: any) => string][] = [
    ["無效課號（不在候選清單）", (s) => String(s.invalid_ids)],
    ["沒有列任何課的學生", (s) => String(s.empty)],
    ["討厭晚課 → 少選晚課（Spearman，越負越好）", (s) => s.evening_response_spearman[0].toFixed(2)],
    ["排斥英語授課者選到英語課（候選中約 13%）", (s) => s.english_averse_chosen_vs_base ? pct(s.english_averse_chosen_vs_base[0]) : "—"],
    ["位置偏誤（本系組內平均位置，無偏誤≈0.50）", (s) => s.own_block_position_top5.toFixed(2)],
    ["傾向選實際熱門的課（正＝熱門）", (s) => s.popularity_tilt_top5.toFixed(2)],
  ];
  return (
    <section className="card">
      <h2>LLM 代理人試驗：Haiku vs Sonnet（{llm.students.length} 位學生，各跑兩次）</h2>
      <p className="note">
        同一批模擬學生、同樣約 20 門候選選修，請 LLM 站在學生立場排出志願序（最多 8 門），與模擬目前使用的隨機效用模型比較。
        這只是小樣本試驗：用來判斷「便宜的 Haiku 會不會差很多」，不是正式的模擬。
      </p>
      <div className="scroll"><table>
        <thead><tr><th>指標</th>{MODELS.map((m) => <th key={m} className="num">{MODEL_NAME[m]}</th>)}</tr></thead>
        <tbody>{SROWS.map(([label, f]) => <tr key={label}><td>{label}</td>{MODELS.map((m) => { const s = sc(m); return <td key={m} className="num">{s ? f(s) : "—"}</td>; })}</tr>)}</tbody>
      </table></div>
      <h3>前 5 志願的重疊程度（Jaccard，95% 信賴區間）</h3>
      <div className="scroll"><table><tbody>
        {Object.entries(ag).filter(([, v]) => typeof v === "object").map(([k, v]) => { const b = v as Boot;
          return <tr key={k}><td>{k}</td><td className="num">{b.mean.toFixed(2)}</td><td className="num muted">{b.ci95[0].toFixed(2)}～{b.ci95[1].toFixed(2)}</td></tr>; })}
      </tbody></table></div>
      <p className="muted">
        38 人只能偵測很大的差異；要偵測 0.05 的重疊差異，約需 {String(ag["n_for_0.05"] ?? "—")} 位學生。
        Sonnet 自己兩次的一致度高於跨模型，表示兩個模型的偏好確實不完全相同；但沒有真實學生的志願資料，無法判斷哪一個比較「對」。
      </p>
      <h3>逐位學生：背景、候選課與各模型的排序</h3>
      <div className="row"><label className="muted">學生 <select value={st?.sid} onChange={(e) => setSid(+e.target.value)}>
        {llm.students.map((s) => <option key={s.sid} value={s.sid}>#{s.sid} {s.profile["班級"]}</option>)}
      </select></label></div>
      {st && <>
        <p className="muted">
          {st.profile["班級"]}（{st.profile["年級"]} 年級）· 選修學分預算 {st.profile["選修學分預算"]} · 早課：{st.profile["第1節早課"]} · 晚課：{st.profile["晚上的課"]}
          · 英語授課：{st.profile["英語授課"]} · 本系以外有興趣：{(st.profile["本系以外較有興趣的系"] ?? []).join("、")}
        </p>
        {Object.entries(st.reasons).map(([m, r]) => r ? <p key={m} className="muted"><b>{MODEL_NAME[m]}</b>：{r}</p> : null)}
        <div className="scroll"><table>
          <thead><tr><th>候選課</th><th>開課</th><th>時間</th><th className="num">學分</th><th className="num">實際人數</th>
            {MODELS.map((m) => <th key={m} className="num">{MODEL_NAME[m]}</th>)}</tr></thead>
          <tbody>{st.candidates.map((c) => <tr key={c.id}>
            <td>{c.課名}{c.英語授課 && <span className="tag">英語</span>}</td><td>{c.開課}</td><td>{c.時間}</td>
            <td className="num">{c.學分}</td><td className="num">{st.people[c.id]}</td>
            {MODELS.map((m) => <td key={m} className="num">{rankOf[m][c.id] ?? ""}</td>)}
          </tr>)}</tbody>
        </table></div>
        <p className="muted">數字＝該模型的志願順位（1＝最想選）；空白＝沒有選。</p>
      </>}
    </section>
  );
}

function TimePrefPart({ tp }: { tp: any }) {
  const m = tp.main;
  return (
    <section className="card">
      <h2>學生的時段偏好：由歷年資料估計</h2>
      <p className="note">
        自然實驗：同一門課、同一位老師換了時段，修課人數怎麼變（雙向固定效果，{m.n_terms} 學期、{m.n_courses} 門課、
        其中 {m.courses_with_time_change} 門換過時段）。只用選修與通識（必修是預排的，時段不影響人數）。
      </p>
      <div className="scroll"><table>
        <thead><tr><th>每多一節排在</th><th className="num">修課人數變化</th><th className="num">標準誤</th></tr></thead>
        <tbody>{Object.entries(m.coef).map(([k, v]: [string, any]) => <tr key={k}><td>{k}</td>
          <td className={`num ${Math.abs(v.beta) > 1.96 * v.se ? "warn" : ""}`}>{v.pct_per_period.toFixed(1)}%</td>
          <td className="num muted">±{(v.se * 100).toFixed(1)}%</td></tr>)}</tbody>
      </table></div>
      <p className="muted">
        只有早八顯著（約 −5.5%／節）；模擬原本假設的早八厭惡（約 −33%／節）明顯高估，已改用資料估計值。
        晚間的組內估計不顯著，但晚間課的日間生明顯較少，保留原假設。限制：換時段不是隨機的、滿額課的人數被名額截斷。
      </p>
    </section>
  );
}

function PopulationPart({ pop }: { pop: any }) {
  const st = pop.stat, cat = pop.by_category ?? {};
  const f = (x: number) => (x == null ? "—" : x.toFixed(2));
  return (
    <section className="card">
      <h2>全母體 Haiku 代理人：{st.students_total.toLocaleString()} 位模擬學生</h2>
      <p className="note">
        每位模擬學生的候選選修（不與必修衝堂，平均約 20 門）交給 Haiku，站在學生立場排志願（共 55 批），再跑北科選課機制，
        把各課選上人數與 115-1 實際人數比較。對照：隨機效用模型（同樣的候選課，參數由去年校準，同樣沒看過今年人數）與「沿用去年人數」。
      </p>
      <div className="row">
        <span className="stat"><div className="v">{(st.students_with_output).toLocaleString()}</div><div className="k">有輸出的學生（缺 {st.missing}）</div></span>
        <span className="stat"><div className="v">{st.invalid_ids}</div><div className="k">無效課號（已剔除）</div></span>
        <span className="stat"><div className="v">{(pop.llm_choice_stats.first_choice_general_share * 100).toFixed(1)}%</div><div className="k">第一志願是通識的比例</div></span>
      </div>
      <div className="scroll"><table>
        <thead><tr><th>與實際人數的等級相關（Spearman）</th><th className="num">Haiku 代理人</th><th className="num">隨機效用模型</th><th className="num">沿用去年人數</th></tr></thead>
        <tbody>
          <tr><td>全部 {pop.courses} 門</td><td className="num warn">{f(pop.spearman_vs_actual.LLM)}</td><td className="num">{f(pop.spearman_vs_actual["RUM（去年校準）"])}</td><td className="num">—</td></tr>
          <tr><td>去年開過的 {pop.seen_courses} 門</td><td className="num warn">{f(pop.spearman_vs_actual_seen.LLM)}</td><td className="num">{f(pop.spearman_vs_actual_seen["RUM（去年校準）"])}</td><td className="num good">{f(pop.spearman_vs_actual_seen["沿用去年人數"])}</td></tr>
          {Object.entries(cat).map(([k, v]: [string, any]) => <tr key={k}><td>{k}（{v.courses} 門）</td><td className="num">{f(v.spearman_LLM)}</td><td className="num">{f(v.spearman_RUM)}</td><td className="num">—</td></tr>)}
        </tbody>
      </table></div>
      <div className="scroll"><table>
        <thead><tr><th>選上總人數</th><th className="num">Haiku</th><th className="num">隨機效用模型</th><th className="num">實際（含研究所、他部）</th></tr></thead>
        <tbody>{Object.entries(cat).map(([k, v]: [string, any]) => <tr key={k}><td>{k}</td><td className="num">{Math.round(v.total_LLM).toLocaleString()}</td>
          <td className="num">{Math.round(v.total_RUM).toLocaleString()}</td><td className="num">{v.total_actual.toLocaleString()}</td></tr>)}</tbody>
      </table></div>
      <p className="muted">
        負相關來自組成：Haiku 幾乎不選通識（第一志願只有約 5% 是通識），但通識是實際上人數最多的課（學生要修滿通識學分才能畢業）。
        提示中沒有提到畢業的通識學分要求，Haiku 也不知道北科哪些課熱門，所以在「哪門課人多」的預測上明顯輸給經人數校準的模型與「沿用去年人數」。
        在系所選修之內 Haiku 有正相關（0.26），但仍低於隨機效用模型（0.41）。候選課是抽樣的，模擬人數會系統性偏低，請看相關而非絕對人數。
      </p>
    </section>
  );
}
