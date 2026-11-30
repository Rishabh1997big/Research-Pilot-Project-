"use client";

/* D9: the report's analysis (sentiment and recommendations) under the download row of the report page.
   States: loading, none yet ("Run analysis"), running (checks every 2 s), done, stale (the report changed since),
   failed (the server's plain message). Every label is a written word, never a colour alone. Details stay folded
   so the report itself is not pushed down. */

import { Fragment, useEffect, useRef, useState } from "react";
import {
  ApiError,
  getAnalysis,
  runAnalysis,
  type Analysis,
  type AnalysisStatus,
  type RecommendationKind,
  type SentimentLabel,
} from "@/lib/api";

export type SectionRef = { section_id: string; index: number; title: string };

const LABELS: Record<SentimentLabel, string> = {
  positive: "Positive",
  neutral: "Neutral",
  negative: "Negative",
  mixed: "Mixed",
  insufficient: "Not enough text",
};
const KINDS: { kind: RecommendationKind; title: string }[] = [
  { kind: "takeaway", title: "Takeaways" },
  { kind: "opportunity", title: "Opportunities" },
  { kind: "risk", title: "Risks" },
  { kind: "next_step", title: "Next steps" },
];
const POLL_MS = 2000;

type View =
  | { state: "loading" }
  | { state: "none" }
  | { state: "running"; analysis: Analysis | null }
  | { state: "done"; analysis: Analysis; stale: boolean }
  | { state: "failed"; message: string; analysis: Analysis | null; stale: boolean }
  | { state: "error"; message: string };

function toView(status: AnalysisStatus | null): View {
  if (!status) return { state: "none" };
  if (status.status === "running") return { state: "running", analysis: status.analysis };
  if (status.status === "failed")
    return { state: "failed", message: status.message ?? "The analysis could not be made.", analysis: status.analysis, stale: status.stale };
  if (status.analysis) return { state: "done", analysis: status.analysis, stale: status.stale };
  return { state: "none" };
}

const messageOf = (e: unknown) => (e instanceof Error ? e.message : String(e));
const shown = (view: View): Analysis | null => ("analysis" in view ? view.analysis : null);

export default function AnalysisPanel({ reportId, sections }: { reportId: string; sections: SectionRef[] }) {
  const [view, setView] = useState<View>({ state: "loading" });
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const alive = useRef(true);
  const [tick, setTick] = useState(0); // a new value checks the server again

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    let current = true;
    getAnalysis(reportId)
      .then((status) => current && setView(toView(status)))
      .catch((e) => current && setView({ state: "error", message: messageOf(e) }));
    return () => {
      current = false;
    };
  }, [reportId, tick]);

  useEffect(() => {
    if (view.state !== "running") return;
    const timer = setTimeout(() => setTick((n) => n + 1), POLL_MS);
    return () => clearTimeout(timer);
  }, [view]);

  const start = async () => {
    setStarting(true);
    setProblem(null);
    const previous = shown(view);
    try {
      await runAnalysis(reportId);
      if (alive.current) setView({ state: "running", analysis: previous });
    } catch (e) {
      if (e instanceof ApiError && e.code === "E_ANALYSIS_RUNNING") setView({ state: "running", analysis: previous });
      else setProblem(messageOf(e));
    } finally {
      setStarting(false);
    }
  };

  const analysis = shown(view);
  const stale = (view.state === "done" || view.state === "failed") && view.stale;
  const running = view.state === "running";

  return (
    <section aria-labelledby="analysis-title" className="mt-10 border-t border-ink/15 pt-6">
      <div className="flex flex-wrap items-center gap-x-7 gap-y-1">
        <h2 id="analysis-title" className="eyebrow text-slate">
          Analysis
        </h2>
        {view.state === "loading" && <span className="text-sm text-slate">Checking…</span>}
        {(view.state === "none" || view.state === "error") && (
          <button type="button" className="link-line" disabled={starting} onClick={start}>
            {starting ? "Starting…" : "Run analysis"} <span className="arrow" aria-hidden>→</span>
          </button>
        )}
        {running && (
          <p role="status" aria-live="polite" className="text-sm text-slate">
            Reading the report for sentiment and recommendations. This takes up to a minute.
          </p>
        )}
        {(view.state === "done" || view.state === "failed") && (
          <button type="button" className="link-line" disabled={starting} onClick={start}>
            {starting ? "Starting…" : stale ? "Run it again" : "Run again"} <span className="arrow" aria-hidden>→</span>
          </button>
        )}
      </div>
      {view.state === "none" && (
        <p className="mt-2 max-w-[60ch] text-sm text-slate">
          Sentiment for each section and source, plus takeaways, opportunities, risks and next steps, each linked to the report.
        </p>
      )}
      {stale && (
        <p role="status" className="mt-2 text-sm text-ember-text">
          The report changed since this analysis. Run it again.
        </p>
      )}
      {view.state === "failed" && (
        <p role="alert" className="mt-2 text-sm text-ember-text">
          {view.message}
        </p>
      )}
      {view.state === "error" && (
        <p role="alert" className="mt-2 text-sm text-ember-text">
          {view.message}
        </p>
      )}
      {problem && (
        <p role="alert" className="mt-2 text-sm text-ember-text">
          {problem}
        </p>
      )}
      {analysis && <AnalysisBody analysis={analysis} sections={sections} current={!stale && !running} />}
    </section>
  );
}

function AnalysisBody({ analysis, sections, current }: { analysis: Analysis; sections: SectionRef[]; current: boolean }) {
  const byId = new Map(sections.map((s) => [s.section_id, s]));
  const number = (id: string) => String(byId.get(id)?.index ?? "").padStart(2, "0");
  const overall = analysis.overall;
  const made = analysis.created_at.slice(0, 10);

  return (
    <div className={current ? "" : "opacity-70"}>
      <p className="mt-4 max-w-[68ch] leading-[1.7]">
        <span className="font-semibold">Overall: {LABELS[overall.label]}.</span> {overall.justification}
        <Sources ids={overall.evidence_source_ids} />
      </p>
      <details className="group mt-3">
        <summary className="link-line cursor-pointer list-none text-sm [&::-webkit-details-marker]:hidden">
          <span className="group-open:hidden">Show sections, sources and recommendations</span>
          <span className="hidden group-open:inline">Hide the details</span>
          <span className="arrow transition-transform group-open:rotate-90" aria-hidden>
            →
          </span>
        </summary>

        <h3 className="eyebrow mt-6 text-slate">By section</h3>
        <ul className="mt-3 space-y-3">
          {analysis.sections.map((s) => (
            <li key={s.section_id} className="grid grid-cols-[2.5rem_1fr] gap-2 text-sm">
              <span className="tabular-nums text-ember-text">{number(s.section_id)}</span>
              <span>
                <a href={`#section-${s.section_id}`} className="underline-offset-2 hover:underline">
                  {byId.get(s.section_id)?.title ?? s.section_id}
                </a>
                <span className="font-semibold">: {LABELS[s.label]}.</span>{" "}
                <span className="text-slate">{s.justification}</span>
              </span>
            </li>
          ))}
        </ul>

        {KINDS.map(({ kind, title }) => {
          const items = analysis.recommendations.filter((r) => r.kind === kind);
          if (!items.length) return null;
          return (
            <Fragment key={kind}>
              <h3 className="eyebrow mt-8 text-slate">{title}</h3>
              <ul className="mt-3 space-y-3">
                {items.map((r, i) => (
                  <li key={i} className="max-w-[68ch] text-sm leading-[1.65]">
                    {r.text}
                    <Sources ids={r.source_ids} />
                    <span className="text-slate">
                      {" "}
                      · in{" "}
                      {r.section_ids.map((id, j) => (
                        <Fragment key={id}>
                          {j > 0 && ", "}
                          <a href={`#section-${id}`} className="underline-offset-2 hover:underline" aria-label={`section ${number(id)}`}>
                            {number(id)}
                          </a>
                        </Fragment>
                      ))}
                    </span>
                  </li>
                ))}
              </ul>
            </Fragment>
          );
        })}

        {analysis.sources.length > 0 && (
          <>
            <h3 className="eyebrow mt-8 text-slate">How each source is used</h3>
            <ul className="mt-3 space-y-2">
              {analysis.sources.map((s) => (
                <li key={s.source_id} className="grid grid-cols-[2.5rem_1fr] gap-2 text-sm">
                  <a href={`#source-${s.source_id}`} className="tabular-nums text-ember-text underline-offset-2 hover:underline">
                    {s.source_id}
                  </a>
                  <span>
                    <span className="font-semibold">{LABELS[s.label]}.</span> <span className="text-slate">{s.justification}</span>
                  </span>
                </li>
              ))}
            </ul>
          </>
        )}

        {analysis.warnings.length > 0 && (
          <>
            <h3 className="eyebrow mt-8 text-slate">Notes</h3>
            <ul className="mt-3 space-y-1 text-sm text-slate">
              {analysis.warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </>
        )}
      </details>
      <p className="mt-3 text-xs text-slate">
        Made {made} with {analysis.model}.{current ? " Downloads include this analysis." : ""}
      </p>
    </div>
  );
}

function Sources({ ids }: { ids: number[] }) {
  if (!ids.length) return null;
  return (
    <sup className="ml-0.5 text-[0.7em]">
      {ids.map((n, i) => (
        <Fragment key={n}>
          {i > 0 && <span className="text-slate">,</span>}
          <a href={`#source-${n}`} className="mx-px text-ember-text underline-offset-2 hover:underline" aria-label={`source ${n}`}>
            {n}
          </a>
        </Fragment>
      ))}
    </sup>
  );
}
