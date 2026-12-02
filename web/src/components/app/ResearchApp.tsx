"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AccountMenu } from "@/components/account/AccountKit";
import AnalysisPanel from "@/components/app/AnalysisPanel";
import ChangeRequest from "@/components/app/ChangeRequest";
import LiveDesk from "@/components/app/LiveDesk";
import {
  ApiError,
  DOWNLOAD_FORMATS,
  FINISHED,
  INTERRUPTED_MESSAGE,
  MAX_SECTIONS,
  OutlineRejected,
  approveOutline,
  ask,
  cancelResearch,
  downloadReport,
  createChat,
  getChat,
  getProgress,
  getReport,
  prepareChat,
  outlineProblems,
  getRun,
  resumeResearch,
  startResearch,
  type ChatCitation,
  type ChatSource,
  type DownloadFormat,
  type Progress,
  type Report,
  type Section,
} from "@/lib/api";

type Stage = "topic" | "planning" | "outline" | "writing" | "report";
type ChatMessage = { role: "user" | "assistant"; content: string; sources?: ChatSource[]; citations?: ChatCitation[] };

const STEPS: { stage: Stage; label: string }[] = [
  { stage: "topic", label: "Ask" },
  { stage: "outline", label: "Approve" },
  { stage: "writing", label: "Write" },
  { stage: "report", label: "Read & ask" },
];

/** The working app: topic -> outline review -> writing (sections appear as they finish) -> report + chat. Same steps
 * and rules as the Streamlit UI, against the same API. */
export default function ResearchApp() {
  const [stage, setStage] = useState<Stage>("topic");
  const [topic, setTopic] = useState("");
  const [runId, setRunId] = useState("");
  const [sections, setSections] = useState<Section[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [problems, setProblems] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [chatId, setChatId] = useState<string | null>(null); // an earlier chat to carry on (/app?run=...&chat=...)
  const [pollRound, setPollRound] = useState(0); // bumped to restart polling (after Resume)

  const begin = useCallback(async (text: string) => {
    const clean = text.split(/\s+/).filter(Boolean).join(" ");
    if (clean.length < 3) {
      setError("Type a topic of at least 3 characters.");
      return;
    }
    setTopic(clean);
    setError(null);
    setSuggestions([]);
    // nothing of an earlier run may leak into the new one (its live desk, report, chat or progress)
    setRunId("");
    setSections([]);
    setReport(null);
    setChatId(null);
    setProgress(null);
    setProblems([]);
    setStage("planning");
    try {
      const planned = await startResearch(clean, setRunId);
      setRunId(planned.runId);
      setSections(planned.sections);
      setProblems([]);
      setStage("outline");
    } catch (e) {
      setStage("topic");
      setError(e instanceof Error ? e.message : String(e));
      if (e instanceof ApiError) setSuggestions(e.suggestions);
    }
  }, []);

  const restart = useCallback(() => {
    window.history.replaceState(null, "", "/app");
    setChatId(null);
    setStage("topic");
    setRunId("");
    setSections([]);
    setReport(null);
    setProgress(null);
    setError(null);
    setProblems([]);
  }, []);

  // the stage when this page is shown again, read by the effect below without making it re-run on every stage change
  const stageRef = useRef<Stage>(stage);
  useEffect(() => {
    stageRef.current = stage;
  }, [stage]);

  // /app?topic=... (from the landing page) starts at once; /app?run=<id> reopens a finished report, or the writing
  // screen of a report that is still being written (or was interrupted by a server restart: Resume is shown there).
  // Scheduled after the first paint and cancelled on clean-up, so it runs exactly once even when React mounts the
  // component twice (development's strict mode); the URL is tidied only when it actually runs.
  // Next keeps this page's state between visits (cacheComponents), and this effect runs again each time the page is
  // shown: so a plain /app after a finished report starts on the topic page, like a fresh load, instead of showing
  // the old report again. A run still being planned or reviewed is kept.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const finished = params.get("run");
    const fromLanding = params.get("topic");
    if (!finished && !fromLanding) {
      if (stageRef.current === "report") restart();
      return;
    }
    const timer = setTimeout(async () => {
      if (fromLanding) {
        window.history.replaceState(null, "", "/app");
        void begin(fromLanding);
        return;
      }
      try {
        const run = await getRun(finished as string).catch(() => null); // unknown: open it as a report, as before
        if (run?.writing) {
          setRunId(finished as string);
          setTopic(run.topic);
          setSections(run.sections);
          setProgress(null);
          setStage("writing");
          return;
        }
        const opened = await getReport(finished as string);
        setRunId(finished as string);
        setTopic(opened.title);
        setReport(opened);
        setChatId(params.get("chat"));
        setStage("report");
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }, 0);
    return () => clearTimeout(timer);
  }, [begin, restart]);

  const approve = async () => {
    setBusy(true);
    setProblems([]);
    try {
      await approveOutline(runId, sections);
      setProgress(null);
      setStage("writing");
    } catch (e) {
      if (e instanceof OutlineRejected) setProblems(e.problems);
      else setProblems([e instanceof Error ? e.message : String(e)]);
    } finally {
      setBusy(false);
    }
  };

  // writing: ask for the state of the run every second until the report is ready
  useEffect(() => {
    if (stage !== "writing" || !runId) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const p = await getProgress(runId);
        if (!alive) return;
        setProgress(p);
        setError(null); // the API answers again (e.g. after a restart): drop the old "cannot reach" message
        if (FINISHED.has(p.status)) {
          setReport(await getReport(runId));
          setStage("report");
          return;
        }
        if (p.problem || p.interrupted) return; // shown on screen; the person decides what next
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : String(e));
      }
      if (alive) timer = setTimeout(poll, 1000);
    };
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [stage, runId, pollRound]);

  const resume = async () => {
    try {
      await resumeResearch(runId);
      setProgress(null);
      setError(null);
      setPollRound((n) => n + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  // while writing (and so on the report that follows), the address is /app?run=<id>: a page reload (or a server
  // restart) finds the run again. A report always arrives with that address already (from the writing step or from
  // /app?run=...), so the report step is left alone here: when this page is shown again at a plain /app or with a new
  // ?topic=, the old report must not put its address back (that reopened the old report instead of the new topic).
  useEffect(() => {
    if (!runId || stage !== "writing") return;
    if (new URLSearchParams(window.location.search).has("topic")) return; // a new topic is about to start
    const address = `/app?run=${encodeURIComponent(runId)}`;
    if (window.location.pathname + window.location.search !== address) window.history.replaceState(null, "", address);
  }, [stage, runId]);

  // every new step starts at the top of the page
  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, [stage]);

  const current = stage === "planning" ? "topic" : stage;
  return (
    <div className="min-h-[100svh]">
      <header className="flex items-center justify-between border-b border-ink/10 px-6 py-4 md:px-12">
        <Link href="/" className="link-line display text-xl">
          ResearchPilot
        </Link>
        <ol className="flex gap-4 text-sm md:gap-8" aria-label="Steps">
          {STEPS.map((s, i) => {
            const index = STEPS.findIndex((x) => x.stage === current);
            const state = i < index ? "done" : i === index ? "now" : "next";
            return (
              <li key={s.stage} className={`flex items-center gap-2 ${state === "now" ? "text-ink" : state === "done" ? "text-slate" : "text-slate/80"}`}>
                <span className={`tabular-nums ${state === "now" ? "text-ember-text" : ""}`}>0{i + 1}</span>
                <span className="hidden sm:inline">{s.label}</span>
              </li>
            );
          })}
        </ol>
        <AccountMenu />
      </header>

      <main className="px-6 pb-24 md:px-12">
        {(stage === "topic" || stage === "planning") && (
          <TopicStep stage={stage} topic={topic} runId={runId} error={error} suggestions={suggestions} onStart={begin} />
        )}
        {stage === "outline" && (
          <OutlineStep
            topic={topic}
            sections={sections}
            setSections={setSections}
            problems={problems}
            busy={busy}
            onApprove={approve}
            onCancel={async () => {
              try {
                await cancelResearch(runId);
              } finally {
                restart();
              }
            }}
          />
        )}
        {stage === "writing" && (
          <WritingStep
            topic={topic}
            runId={runId}
            sections={sections}
            progress={progress}
            error={error}
            onResume={resume}
            onRestart={restart}
          />
        )}
        {stage === "report" && report && (
          <ReportStep report={report} runId={runId} chatId={chatId} onRestart={restart} onReportChanged={setReport} />
        )}
      </main>
    </div>
  );
}

const NO_TITLES: Record<string, string> = {};

/* ---------------------------------------------------------------- 01 topic */

function TopicStep({
  stage,
  topic,
  runId,
  error,
  suggestions,
  onStart,
}: {
  stage: Stage;
  topic: string;
  runId: string;
  error: string | null;
  suggestions: string[];
  onStart: (t: string) => void;
}) {
  const [text, setText] = useState(topic);
  const planning = stage === "planning";
  return (
    <section className="grid gap-12 pt-[12vh] md:grid-cols-12" aria-labelledby="topic-title">
      <div className="md:col-span-8">
        <p className="eyebrow text-slate">01 · Ask</p>
        <h1 id="topic-title" className="display mt-6 text-[clamp(3rem,8vw,8rem)]">
          What should we <em className="text-ember">research</em>?
        </h1>
        <form
          className="mt-14 flex flex-col gap-6 md:flex-row md:items-end"
          onSubmit={(e) => {
            e.preventDefault();
            onStart(text);
          }}
        >
          <label className="flex-1">
            <span className="eyebrow text-slate">Topic</span>
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              disabled={planning}
              maxLength={300}
              placeholder="Global art market size in 2025"
              className="mt-3 block w-full border-0 border-b border-ink/30 bg-transparent pb-3 text-[clamp(1.3rem,2.4vw,2rem)] transition-colors placeholder:text-slate hover:border-ink focus:border-ember disabled:opacity-50"
            />
          </label>
          <button type="submit" className="btn-ink" disabled={planning}>
            {planning ? "Planning the outline…" : "Plan the research"} <span aria-hidden>→</span>
          </button>
        </form>

        {error && (
          <div className="mt-8 border-t border-ember pt-3" role="alert">
            <p>{error}</p>
            {suggestions.length > 0 && (
              <div className="mt-5 flex flex-wrap gap-3">
                {suggestions.map((s) => (
                  <button key={s} type="button" className="btn-ghost text-sm" onClick={() => onStart(s)}>
                    {s} <span aria-hidden>→</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
      {planning && runId ? (
        <div className="md:col-span-4 md:col-start-9 md:self-end">
          <LiveDesk runId={runId} titles={NO_TITLES} compact />
        </div>
      ) : (
        <aside className="text-slate md:col-span-3 md:col-start-10 md:self-end">
          <p className="leading-relaxed">
            One line is enough. You will see the outline before anything is written, and every claim in the report
            cites the page it came from.
          </p>
        </aside>
      )}
    </section>
  );
}

/* ---------------------------------------------------------------- 02 outline */

function OutlineStep({
  topic,
  sections,
  setSections,
  problems,
  busy,
  onApprove,
  onCancel,
}: {
  topic: string;
  sections: Section[];
  setSections: (s: Section[]) => void;
  problems: string[];
  busy: boolean;
  onApprove: () => void;
  onCancel: () => void;
}) {
  const update = (i: number, patch: Partial<Section>) => setSections(sections.map((s, j) => (j === i ? { ...s, ...patch } : s)));
  const live = outlineProblems(sections);
  return (
    <section className="pt-[8vh]" aria-labelledby="outline-title">
      <div className="grid gap-8 md:grid-cols-12">
        <div className="md:col-span-8">
          <p className="eyebrow text-slate">02 · Approve the plan</p>
          <h1 id="outline-title" className="display mt-6 text-[clamp(2.4rem,5.5vw,5rem)]">
            {topic}
          </h1>
        </div>
        <p className="leading-relaxed text-slate md:col-span-3 md:col-start-10 md:self-end">
          The research has already started reading in the background. Change anything you like: edited sections are
          simply searched again.
        </p>
      </div>

      <ol className="mt-16 border-t border-ink/15">
        {sections.map((s, i) => (
          <li key={s.id ?? `new-${i}`} className="group grid gap-6 border-b border-ink/15 py-8 md:grid-cols-12">
            <span className="display text-4xl text-slate transition-colors group-focus-within:text-ember md:col-span-1">
              {String(i + 1).padStart(2, "0")}
            </span>
            <div className="space-y-4 md:col-span-9">
              <input
                aria-label={`Section ${i + 1} title`}
                value={s.title}
                onChange={(e) => update(i, { title: e.target.value })}
                className="display block w-full border-0 border-b border-transparent bg-transparent pb-1 text-[clamp(1.5rem,2.6vw,2.4rem)] transition-colors hover:border-ink/20 focus:border-ember"
              />
              <textarea
                aria-label={`Section ${i + 1} goal`}
                value={s.goal}
                onChange={(e) => update(i, { goal: e.target.value })}
                rows={2}
                className="block w-full resize-none border-0 border-b border-transparent bg-transparent text-slate transition-colors hover:border-ink/20 focus:border-ember"
              />
              <label className="block text-sm text-slate">
                <span className="eyebrow">Subtopics, comma separated</span>
                <input
                  value={s.subtopics.join(", ")}
                  onChange={(e) =>
                    update(i, {
                      subtopics: e.target.value
                        .split(",")
                        .map((t) => t.trim())
                        .filter(Boolean),
                    })
                  }
                  className="mt-2 block w-full border-0 border-b border-ink/15 bg-transparent pb-1 transition-colors hover:border-ink/40 focus:border-ember"
                />
              </label>
            </div>
            <div className="md:col-span-2 md:text-right">
              <button
                type="button"
                className="link-line text-sm text-slate hover:text-ink"
                onClick={() => setSections(sections.filter((_, j) => j !== i))}
              >
                Remove
              </button>
            </div>
          </li>
        ))}
      </ol>

      <div className="mt-8 flex flex-col gap-6 md:flex-row md:items-start md:justify-between">
        <button
          type="button"
          className="link-line self-start"
          disabled={sections.length >= MAX_SECTIONS}
          onClick={() => setSections([...sections, { title: "", goal: "", subtopics: [] }])}
        >
          Add a section <span className="arrow" aria-hidden>+</span>
        </button>
        <div className="flex flex-col items-start gap-4 md:items-end">
          <div className="flex flex-wrap gap-4">
            <button type="button" className="btn-ghost" onClick={onCancel} disabled={busy}>
              Cancel
            </button>
            <button type="button" className="btn-ink" onClick={onApprove} disabled={busy || live.length > 0}>
              {busy ? "Sending…" : "Approve and write"} <span aria-hidden>→</span>
            </button>
          </div>
          {[...new Set([...live, ...problems])].map((p) => (
            <p key={p} className="max-w-[52ch] border-t border-ember pt-3 text-sm" role="alert">
              {p}
            </p>
          ))}
        </div>
      </div>
    </section>
  );
}

/* ---------------------------------------------------------------- 03 writing */

function WritingStep({
  topic,
  runId,
  sections,
  progress,
  error,
  onResume,
  onRestart,
}: {
  topic: string;
  runId: string;
  sections: Section[];
  progress: Progress | null;
  error: string | null;
  onResume: () => void;
  onRestart: () => void;
}) {
  const titles = useMemo(() => Object.fromEntries(sections.map((s) => [s.id ?? "", s.title])), [sections]);
  const total = progress?.total || sections.length || 1;
  // sections arrive one by one as drafts; the run's own count only moves when they have all finished
  const done = Math.max(progress?.done ?? 0, progress?.ready.length ?? 0);
  const ready = new Map((progress?.ready ?? []).map((r) => [r.title, r]));
  return (
    <section className="grid gap-12 pt-[8vh] lg:grid-cols-12" aria-labelledby="writing-title">
      <div className="lg:col-span-7">
      <p className="eyebrow text-slate">03 · Writing</p>
      <h1 id="writing-title" className="display mt-6 max-w-[18ch] text-[clamp(2.4rem,5.5vw,5rem)]">
        {topic}
      </h1>
      <div className="mt-12 flex items-center gap-6">
        <div className="relative h-px flex-1 bg-ink/15" role="progressbar" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done}>
          <div className="absolute inset-y-0 left-0 bg-ember transition-[width] duration-700" style={{ width: `${(done / total) * 100}%`, height: 2, top: -0.5 }} />
        </div>
        <p className="tabular-nums text-slate">
          {done} of {total} sections
        </p>
      </div>

      {progress?.interrupted && (
        <div className="mt-10 flex flex-col gap-4 border-t border-ember pt-3 md:flex-row md:items-center md:justify-between" role="alert">
          <p>{INTERRUPTED_MESSAGE}</p>
          <button type="button" className="btn-ink" onClick={onResume}>
            Resume <span aria-hidden>→</span>
          </button>
        </div>
      )}
      {(progress?.problem || error) && (
        <div className="mt-10 flex flex-col gap-4 border-t border-ember pt-3 md:flex-row md:items-center md:justify-between" role="alert">
          <p>{progress?.problem ?? error}</p>
          <button type="button" className="btn-ghost" onClick={onRestart}>
            Start again
          </button>
        </div>
      )}

      <ol className="mt-14 space-y-12">
        {sections.map((s, i) => {
          const draft = ready.get(s.title);
          return (
            <li key={s.id ?? i} className="grid gap-4 md:grid-cols-12">
              <span className={`display text-3xl md:col-span-1 ${draft ? "text-ember" : "text-slate/70"}`}>{String(i + 1).padStart(2, "0")}</span>
              <div className="md:col-span-8">
                <h2 className={`display text-[clamp(1.4rem,2.4vw,2.2rem)] ${draft ? "" : "text-slate"}`}>
                  {s.title}
                  {!draft && <span className="ml-3 inline-block h-2 w-2 animate-pulse bg-ember align-middle" aria-label="being written" />}
                </h2>
                {draft && <p className="mt-4 max-w-[68ch] leading-relaxed text-ink/80">{draft.preview}</p>}
              </div>
            </li>
          );
        })}
      </ol>
      {(progress?.ready.length ?? 0) > 0 && (
        <p className="eyebrow mt-12 text-slate">Drafts: the numbered citations are added when the report is finished.</p>
      )}
      </div>
      <div className="order-first lg:order-none lg:col-span-5">
        <div className="lg:sticky lg:top-8">
          <LiveDesk runId={runId} titles={titles} />
        </div>
      </div>
    </section>
  );
}

/* ---------------------------------------------------------------- 04 report + chat */

function cited(text: string, linkColor = "text-ember-text") {
  // "[3]" / "[2, 5]" -> superscript links to the source list (the dark chat panel passes a lighter link colour)
  const parts = text.split(/(\[\d+(?:\s*,\s*\d+)*\])/g);
  return parts.map((part, i) => {
    const m = part.match(/^\[(.+)\]$/);
    if (!m) return <Fragment key={i}>{part}</Fragment>;
    return (
      <sup key={i} className="ml-0.5 text-[0.7em]">
        {m[1].split(",").map((n, j) => (
          <a key={j} href={`#source-${n.trim()}`} className={`mx-px ${linkColor} underline-offset-2 hover:underline`}>
            {n.trim()}
          </a>
        ))}
      </sup>
    );
  });
}

function Downloads({ runId }: { runId: string }) {
  const [busy, setBusy] = useState<DownloadFormat | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const get = async (format: DownloadFormat) => {
    setBusy(format);
    setProblem(null);
    try {
      await downloadReport(runId, format);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="mt-8">
      <div role="group" aria-label="Download the report" className="flex flex-wrap items-center gap-x-7 gap-y-1">
        <span className="eyebrow text-slate">Download</span>
        {DOWNLOAD_FORMATS.map(({ format, label }) => (
          <button key={format} type="button" className="link-line" disabled={busy !== null} onClick={() => get(format)}>
            {busy === format ? `Preparing ${label}…` : label}
          </button>
        ))}
      </div>
      {problem && (
        <p role="alert" className="mt-2 text-sm text-ember-text">
          {problem}
        </p>
      )}
    </div>
  );
}

function ReportStep({
  report,
  runId,
  chatId,
  onRestart,
  onReportChanged,
}: {
  report: Report;
  runId: string;
  chatId: string | null;
  onRestart: () => void;
  onReportChanged: (report: Report) => void;
}) {
  return (
    <section className="grid gap-16 pt-[8vh] lg:grid-cols-12" aria-labelledby="report-title">
      <article className="lg:col-span-7">
        <p className="eyebrow text-slate">04 · Your report</p>
        <h1 id="report-title" className="display mt-6 text-[clamp(2.4rem,5vw,4.6rem)]">
          {report.title}
        </h1>
        <Downloads runId={runId} />
        {/* keyed by version: after a change request it checks again, and shows "out of date" for an older analysis */}
        <AnalysisPanel key={report.version ?? 0} reportId={runId} sections={report.sections} />
        <ChangeRequest runId={runId} report={report} onChanged={onReportChanged} />
        {report.sections.map((s) => (
          <section key={s.section_id} id={`section-${s.section_id}`} className="mt-16 scroll-mt-24 border-t border-ink/15 pt-8">
            <h2 className="display text-[clamp(1.6rem,2.6vw,2.4rem)]">
              <span className="mr-4 text-ember">{String(s.index).padStart(2, "0")}</span>
              {s.title}
            </h2>
            {s.text.split(/\n\n+/).map((para, i) => (
              <p key={i} className={`mt-5 max-w-[68ch] leading-[1.75] ${s.status === "failed" || s.status === "no_info" ? "text-slate italic" : ""}`}>
                {cited(para)}
              </p>
            ))}
          </section>
        ))}
        <section className="mt-20 border-t border-ink/15 pt-8" aria-labelledby="sources-title">
          <h2 id="sources-title" className="eyebrow text-slate">
            Sources
          </h2>
          <ol className="mt-6 space-y-3">
            {report.sources.map((src) => (
              <li key={src.id} id={`source-${src.id}`} className="grid grid-cols-[2.5rem_1fr] gap-2 text-sm scroll-mt-24">
                <span className="tabular-nums text-ember-text">{src.id}</span>
                <a href={src.url} target="_blank" rel="noreferrer noopener" className="link-line min-h-0 break-all">
                  {src.title || src.domain || src.url}
                </a>
              </li>
            ))}
          </ol>
        </section>
        <button type="button" className="link-line mt-16" onClick={onRestart}>
          Research something else <span className="arrow" aria-hidden>→</span>
        </button>
      </article>
      <div className="lg:col-span-5">
        <div className="lg:sticky lg:top-8">
          {/* keyed: another report (or another earlier chat) gets a fresh chat, never the previous one's */}
          <Chat key={`${report.report_id}:${chatId ?? ""}`} report={report} runId={runId} chatId={chatId} />
        </div>
      </div>
    </section>
  );
}

function Chat({ report, runId, chatId }: { report: Report; runId: string; chatId: string | null }) {
  // the chat depends on the report's id, not on the object: a new version after a change request keeps the
  // conversation (the chatbot already answers from the new version)
  const reportId = report.report_id;
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [ready, setReady] = useState(false); // the chatbot has the report: questions can be asked
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    // an earlier chat from "My reports & chats" carries on with its messages; otherwise (or if it cannot be opened)
    // a new chat starts with the first question (not here: every opening of a report used to leave an empty chat)
    const earlier = chatId
      ? getChat(chatId)
          .then((chat) => (chat.report_id === reportId ? chat : null))
          .catch(() => null)
      : Promise.resolve(null);
    earlier
      .then(async (chat) => {
        if (!alive) return;
        if (chat) {
          setMessages(chat.messages);
          setSessionId(chat.id);
          setReady(true);
          return;
        }
        await prepareChat(runId, { report_id: reportId });
        if (alive) setReady(true);
      })
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      alive = false;
    };
  }, [runId, reportId, chatId]);

  useEffect(() => {
    // braces on purpose: an effect must return nothing or a clean-up function, and newer browsers make
    // scrollIntoView return a Promise (returning it crashed the whole page with "destroy is not a function")
    bottom.current?.scrollIntoView({ block: "nearest" });
  }, [messages, sending]);

  const send = async (event: React.FormEvent) => {
    event.preventDefault();
    const question = text.trim();
    if (!question || !ready || sending) return;
    setText("");
    setError(null);
    setMessages((m) => [...m, { role: "user", content: question }]);
    setSending(true);
    try {
      let id = sessionId;
      if (!id) {
        id = await createChat(report); // the first question of a new chat
        setSessionId(id);
      }
      const reply = await ask(id, question);
      setMessages((m) => [...m, { role: "assistant", content: reply.answer, sources: reply.sources, citations: reply.citations }]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="flex max-h-[86svh] flex-col bg-ink p-6 text-paper md:p-8" aria-labelledby="chat-title">
      <p id="chat-title" className="eyebrow text-paper/60">
        Ask the report
      </p>
      <div className="mt-6 flex-1 space-y-6 overflow-y-auto pr-1" aria-live="polite">
        {messages.length === 0 && (
          <p className="display text-2xl text-paper/70">
            Try <em className="text-ember">&ldquo;hello&rdquo;</em>, a number from the report, or &ldquo;do the sources disagree?&rdquo;
          </p>
        )}
        {messages.map((m, i) =>
          m.role === "user" ? (
            <p key={i} className="display text-xl">
              {m.content}
            </p>
          ) : (
            <div key={i} className="border-l border-paper/20 pl-4">
              <p className="whitespace-pre-line leading-relaxed text-paper/85">
                {m.citations && m.citations.length > 0 ? cited(m.content, "text-ember") : m.content}
              </p>
              {m.citations && m.citations.length > 0 ? (
                <details className="mt-3 text-sm text-paper/60">
                  <summary className="link-line min-h-0 cursor-pointer">Sources ({m.citations.length})</summary>
                  <ul className="mt-2 space-y-2">
                    {m.citations.map((c) => (
                      <li key={c.number}>
                        <a href={`#source-${c.number}`} className="text-ember underline-offset-2 hover:underline">
                          [{c.number}]
                        </a>{" "}
                        {c.title || c.url}
                        {c.url && (
                          <a href={c.url} target="_blank" rel="noreferrer noopener" className="ml-2 underline-offset-2 hover:text-paper hover:underline">
                            ↗
                          </a>
                        )}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : m.sources && m.sources.length > 0 && (
                <details className="mt-3 text-sm text-paper/60">
                  <summary className="link-line min-h-0 cursor-pointer">Sources ({m.sources.length})</summary>
                  <ul className="mt-2 space-y-2">
                    {m.sources.map((s, j) => (
                      <li key={j}>
                        <span className="text-ember">{s.number ? `[E${s.number}] ` : ""}</span>
                        {s.section}
                        {s.urls.map((u) => (
                          <a key={u} href={u} target="_blank" rel="noreferrer noopener" className="ml-2 underline-offset-2 hover:text-paper hover:underline">
                            ↗
                          </a>
                        ))}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          ),
        )}
        {sending && (
          <p className="flex items-center gap-3 text-paper/60" role="status">
            <span className="inline-block h-2 w-2 animate-pulse bg-ember" aria-hidden /> Reading the report…
          </p>
        )}
        <div ref={bottom} />
      </div>
      {error && (
        <p className="mt-4 border-t border-ember pt-3 text-sm" role="alert">
          {error}
        </p>
      )}
      <form onSubmit={send} className="mt-6 flex items-end gap-3 border-t border-paper/15 pt-5">
        <label className="flex-1">
          <span className="sr-only">Your question</span>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            disabled={!ready}
            placeholder={ready ? "Ask about the report" : "Opening the chat…"}
            maxLength={2000}
            className="w-full border-0 border-b border-paper/25 bg-transparent pb-2 transition-colors placeholder:text-paper/60 hover:border-paper/60 focus:border-ember"
          />
        </label>
        <button
          type="submit"
          disabled={!ready || sending || !text.trim()}
          className="min-h-[44px] border border-paper/40 px-4 transition-colors hover:border-ember hover:bg-ember hover:text-ink disabled:opacity-40"
        >
          Ask
        </button>
      </form>
    </div>
  );
}
