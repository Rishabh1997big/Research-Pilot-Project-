"use client";

import { useCallback, useEffect, useState } from "react";
import {
  getAnalysis,
  runAnalysis,
  type Analysis,
  type AnalysisStatus,
  type RecommendationKind,
  type Report,
  type SentimentLabel,
} from "@/lib/api";

/* D9: the analysis of a report: overall sentiment, a label per section, how each source leans, and recommendations.
 * Labels are always written as words; colour only repeats what the word says. */

const POLL_MS = 2000;

const LABEL_WORDS: Record<SentimentLabel, string> = {
  positive: "Positive",
  negative: "Negative",
  neutral: "Neutral",
  mixed: "Mixed",
  insufficient: "Not enough information",
};
const LABEL_CLASS: Record<SentimentLabel, string> = {
  positive: "border-ink/40 text-ink",
  negative: "border-ember/60 text-ember-text",
  neutral: "border-ink/20 text-slate",
  mixed: "border-ember/40 text-ink",
  insufficient: "border-ink/15 text-slate italic",
};
const KINDS: { kind: RecommendationKind; title: string }[] = [
  { kind: "takeaway", title: "Takeaways" },
  { kind: "opportunity", title: "Opportunities" },
  { kind: "risk", title: "Risks" },
  { kind: "next_step", title: "Next steps" },
];

type View = { phase: "checking" } | { phase: "none" } | { phase: "error"; message: string } | ({ phase: "status" } & AnalysisStatus);

/** What the page shows for a report: no analysis yet, an error, or the server's status (no React state here). */
async function load(reportId: string): Promise<View> {
  try {
    const status = await getAnalysis(reportId);
    return status ? { phase: "status", ...status } : { phase: "none" };
  } catch (e) {
    return { phase: "error", message: e instanceof Error ? e.message : String(e) };
  }
}

function Label({ label }: { label: SentimentLabel }) {
  return (
    <span className={`inline-block whitespace-nowrap border px-2 py-0.5 text-xs uppercase tracking-[0.12em] ${LABEL_CLASS[label]}`}>
      {LABEL_WORDS[label]}
    </span>
  );
}

function SourceLinks({ ids }: { ids: number[] }) {
  if (ids.length === 0) return null;
  return (
    <sup className="ml-1 text-[0.75em]">
      {ids.map((n) => (
        <a key={n} href={`#source-${n}`} className="mx-px text-ember-text underline-offset-2 hover:underline" aria-label={`Source ${n}`}>
          [{n}]
        </a>
      ))}
    </sup>
  );
}

export default function AnalysisPanel({ report }: { report: Report }) {
  const reportId = report.report_id;
  const [view, setView] = useState<View>({ phase: "checking" });
  const [starting, setStarting] = useState(false);

  const refresh = useCallback(() => load(reportId).then(setView), [reportId]);

  useEffect(() => {
    let alive = true;
    load(reportId).then((next) => {
      if (alive) setView(next);
    });
    return () => {
      alive = false;
    };
  }, [reportId]);

  const running = view.phase === "status" && view.status === "running";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [running, refresh]);

  const start = async () => {
    setStarting(true);
    try {
      await runAnalysis(reportId);
      await refresh();
    } catch (e) {
      setView({ phase: "error", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setStarting(false);
    }
  };

  const runButton = (label: string) => (
    <button type="button" className="link-line mt-6" disabled={starting || running} onClick={start}>
      {starting ? "Starting…" : label} <span className="arrow" aria-hidden>→</span>
    </button>
  );

  const analysis = view.phase === "status" ? view.analysis : null;
  return (
    <section id="analysis" className="mt-20 scroll-mt-24 border-t border-ink/15 pt-8" aria-labelledby="analysis-title">
      <h2 id="analysis-title" className="eyebrow text-slate">
        Analysis
      </h2>
      <div aria-live="polite">
        {view.phase === "checking" && <p className="mt-6 text-sm text-slate">Checking for an analysis…</p>}
        {view.phase === "none" && (
          <>
            <p className="mt-6 max-w-[60ch] leading-[1.75]">
              Get the overall sentiment, how each section and source leans, and takeaways, opportunities, risks and next
              steps, each linked to the sections and sources behind it.
            </p>
            {runButton("Run analysis")}
          </>
        )}
        {view.phase === "error" && (
          <>
            <p role="alert" className="mt-6 text-sm text-ember-text">
              {view.message}
            </p>
            {runButton("Try again")}
          </>
        )}
        {running && (
          <p className="mt-6 text-sm text-slate">
            <span className="mr-2 inline-block animate-pulse text-ember" aria-hidden>
              ●
            </span>
            {view.message || "The analysis is running."} The page checks every few seconds.
          </p>
        )}
        {view.phase === "status" && view.status === "failed" && (
          <>
            <p role="alert" className="mt-6 text-sm text-ember-text">
              {view.message}
            </p>
            {runButton("Run analysis again")}
          </>
        )}
        {view.phase === "status" && view.stale && !running && (
          <div className="mt-6 border-l-2 border-ember pl-4">
            <p className="text-sm">The report changed since this analysis. Run it again.</p>
            {runButton("Run analysis again")}
          </div>
        )}
      </div>
      {analysis && <AnalysisBody analysis={analysis} report={report} />}
    </section>
  );
}

function AnalysisBody({ analysis, report }: { analysis: Analysis; report: Report }) {
  const titles = new Map(report.sections.map((s) => [s.section_id, s.title]));
  const numbers = new Map(report.sections.map((s) => [s.section_id, String(s.index).padStart(2, "0")]));
  const sourceTitles = new Map(report.sources.map((s) => [s.id, s.title || s.domain || s.url]));
  const sectionLink = (id: string) => (
    <a key={id} href={`#section-${id}`} className="link-line min-h-0">
      {titles.get(id) ?? id}
    </a>
  );
  return (
    <div className="mt-8 space-y-12">
      <div>
        <p className="eyebrow text-slate">Overall</p>
        <div className="mt-3 flex flex-wrap items-baseline gap-3">
          <Label label={analysis.overall.label} />
          {analysis.overall.label !== "insufficient" && (
            <span className="text-xs text-slate">confidence {Math.round(analysis.overall.confidence * 100)}%</span>
          )}
        </div>
        <p className="mt-3 max-w-[68ch] leading-[1.75]">
          {analysis.overall.justification}
          <SourceLinks ids={analysis.overall.evidence_source_ids} />
        </p>
      </div>

      <div>
        <p className="eyebrow text-slate">By section</p>
        <ul className="mt-4 space-y-4">
          {analysis.sections.map((s) => (
            <li key={s.section_id} className="grid gap-1 sm:grid-cols-[minmax(0,14rem)_1fr] sm:gap-4">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="tabular-nums text-ember-text">{numbers.get(s.section_id)}</span>
                {sectionLink(s.section_id)}
              </div>
              <div>
                <Label label={s.label} />
                <p className="mt-1 text-sm leading-relaxed text-slate">
                  {s.justification}
                  <SourceLinks ids={s.evidence_source_ids} />
                </p>
              </div>
            </li>
          ))}
        </ul>
      </div>

      <div>
        <p className="eyebrow text-slate">How the sources lean</p>
        <ul className="mt-4 space-y-3">
          {analysis.sources.map((s) => (
            <li key={s.source_id} className="grid grid-cols-[2.5rem_1fr] gap-2 text-sm">
              <a href={`#source-${s.source_id}`} className="tabular-nums text-ember-text underline-offset-2 hover:underline">
                {s.source_id}
              </a>
              <div>
                <div className="flex flex-wrap items-baseline gap-2">
                  <span className="break-words">{sourceTitles.get(s.source_id) ?? `Source ${s.source_id}`}</span>
                  <Label label={s.label} />
                </div>
                <p className="mt-1 leading-relaxed text-slate">{s.justification}</p>
              </div>
            </li>
          ))}
        </ul>
      </div>

      <div>
        <p className="eyebrow text-slate">Recommendations</p>
        {analysis.recommendations.length === 0 && (
          <p className="mt-4 text-sm text-slate">No recommendations could be linked to the report.</p>
        )}
        {KINDS.map(({ kind, title }) => {
          const items = analysis.recommendations.filter((r) => r.kind === kind);
          if (items.length === 0) return null;
          return (
            <div key={kind} className="mt-6">
              <h3 className="display text-[clamp(1.3rem,2vw,1.7rem)]">{title}</h3>
              <ul className="mt-3 space-y-4">
                {items.map((r, i) => (
                  <li key={i} className="max-w-[68ch] leading-[1.75]">
                    {r.text}
                    <SourceLinks ids={r.source_ids} />
                    <span className="mt-1 flex flex-wrap gap-x-4 text-sm text-slate">
                      <span>From:</span>
                      {r.section_ids.map(sectionLink)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
      </div>

      <p className="text-xs text-slate">
        Analysed {analysis.created_at.slice(0, 10)}
        {analysis.model ? ` by ${analysis.model}` : ""}.
      </p>
      {analysis.warnings.length > 0 && (
        <details className="text-sm text-slate">
          <summary className="cursor-pointer">Notes ({analysis.warnings.length})</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            {analysis.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
