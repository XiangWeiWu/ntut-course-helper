/** 目前學期：取自 meta（後端 /api/meta 或靜態站 data/meta.json）；載入前或失敗時退回 115-1。 */
import { useEffect, useState } from "react";
import { get } from "./api";

export type Term = { year: number; sem: number; label: string; nextLabel: string };

export const makeTerm = (year: number, sem: number): Term =>
  ({ year, sem, label: `${year}-${sem}`, nextLabel: sem === 1 ? `${year}-2` : `${year + 1}-1` });

const FALLBACK = makeTerm(115, 1);
let cached: Promise<Term> | null = null;

export const loadTerm = (): Promise<Term> => {
  if (!cached) {
    cached = get<{ year?: number; sem?: number }>("/api/meta")
      .then((m) => (Number.isInteger(m.year) && Number.isInteger(m.sem) ? makeTerm(m.year!, m.sem!) : FALLBACK))
      .catch(() => FALLBACK);
  }
  return cached;
};

export const useTerm = (): Term => {
  const [t, setT] = useState<Term>(FALLBACK);
  useEffect(() => { loadTerm().then(setT); }, []);
  return t;
};
