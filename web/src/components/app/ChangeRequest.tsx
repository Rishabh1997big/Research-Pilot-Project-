"use client";

/* Ask for a change to a finished report (RA13). The server plans it, the person confirms, and only the affected
 * sections are rewritten; every other section keeps its exact text, and the earlier version is kept. */

import { useEffect, useRef, useState } from "react";

import {
  changeUnderWay,
  confirmChange,
  followChange,
  getReport,
  requestChange,
  type ChangeAction,
  type ChangePlan,
  type Report,
} from "@/lib/api";

type View =
  | { state: "idle" }
  | { state: "planning" }
  | { state: "plan"; plan: ChangePlan }
  | { state: "applying"; plan: ChangePlan | null; done: number; total: number }
  | { state: "cancelling"; plan: ChangePlan };

const EXAMPLES = ["Make section 3 more detailed", "Add a section on government policy", "Replace the weak sources in section 2"];
const MAX_CHARS = 1000;

const messageOf = (e: unknown) => (e instanceof Error ? e.message : String(e));

function describe(action: ChangeAction, report: Report): string {
  const section = report.sections.find((s) => s.section_id === action.section_id);
  const name = section ? `section ${String(section.index).padStart(2, "0")}, “${section.title}”` : "a section";
  switch (action.type) {
    case "expand_section":
      return `Make ${name} more detailed, with one more search round`;
    case "shorten_section":
      return `Shorten ${name}, from the sources it already has`;
    case "replace_sources":
      return `Replace the sources of ${name}: a new search that leaves out its current pages`;
    case "add_section":
      return `Add a new section, “${action.title}”${action.position ? ` at position ${action.position}` : " at the end"}, fully researched`;
    case "remove_section":
      return `Remove ${name}`;
    case "reorder_sections":
      return `Move ${name}${action.position ? ` to position ${action.position}` : ""}`;
    default:
      return action.type.replace(/_/g, " ");
  }
}

export default function ChangeRequest({
  runId,
  report,
  onChanged,
}: {
  runId: string;
  report: Report;
  onChanged: (report: Report) => void;
}) {
  const [view, setView] = useState<View>({ state: "idle" });
  const [text, setText] = useState("");
  const [note, setNote] = useState<string | null>(null); // the server's question, or what happened last
  const [problem, setProblem] = useState<string | null>(null);
  const onChangedRef = useRef(onChanged);
  useEffect(() => {
    onChangedRef.current = onChanged;
  }, [onChanged]);

  // After a page reload: a plan may be waiting for the person, or sections may still be being rewritten.
  useEffect(() => {
    let alive = true;
    changeUnderWay(runId)
      .then(async (found) => {
        if (!alive || !found) return;
        if (found.kind === "plan") {
          setView({ state: "plan", plan: found.plan });
          return;
        }
        setView({ state: "applying", plan: null, done: 0, total: 0 });
        const outcome = await followChange(runId, (done, total) => alive && setView({ state: "applying", plan: null, done, total }));
        if (!alive) return;
        const updated = await getReport(runId);
        onChangedRef.current(updated);
        setNote(outcome.kind === "message" ? outcome.message : `Done. This is version ${updated.version ?? "?"} of the report.`);
        setView({ state: "idle" });
      })
      .catch((e) => alive && setProblem(messageOf(e)));
    return () => {
      alive = false;
    };
  }, [runId]);

  const plan = async (event: React.FormEvent) => {
    event.preventDefault();
    const request = text.trim();
    if (!request) return;
    setNote(null);
    setProblem(null);
    setView({ state: "planning" });
    try {
      const outcome = await requestChange(runId, request);
      if (outcome.kind === "plan") setView({ state: "plan", plan: outcome.plan });
      else if (outcome.kind === "message") {
        setNote(outcome.message);
        setView({ state: "idle" });
      } else await finish(); // the server applied it without asking (RA_CONFIRM_CHANGES=false)
    } catch (e) {
      setProblem(messageOf(e));
      setView({ state: "idle" });
    }
  };

  const finish = async (message: string | null = null) => {
    const updated = await getReport(runId);
    onChanged(updated);
    setText("");
    setNote(message ?? `Done. This is version ${updated.version ?? "?"} of the report; only the changed sections were rewritten.`);
    setView({ state: "idle" });
  };

  const apply = async (current: ChangePlan) => {
    setProblem(null);
    setView({ state: "applying", plan: current, done: 0, total: current.affected_section_ids.length });
    try {
      const outcome = await confirmChange(runId, true, (done, total) =>
        setView({ state: "applying", plan: current, done, total: total || current.affected_section_ids.length }),
      );
      await finish(outcome.kind === "message" ? outcome.message : null);
    } catch (e) {
      setProblem(messageOf(e));
      setView({ state: "idle" });
    }
  };

  const drop = async (current: ChangePlan) => {
    setProblem(null);
    setView({ state: "cancelling", plan: current });
    try {
      await confirmChange(runId, false);
      setNote("The change was not applied. The report is as it was.");
    } catch (e) {
      setProblem(messageOf(e));
    }
    setView({ state: "idle" });
  };

  const busy = view.state !== "idle";

  return (
    <section aria-labelledby="change-title" className="mt-10 border-t border-ink/15 pt-6">
      <h2 id="change-title" className="eyebrow text-slate">
        Ask for a change
      </h2>

      {(view.state === "idle" || view.state === "planning") && (
        <form onSubmit={plan} className="mt-3">
          <label className="block">
            <span className="sr-only">Describe the change</span>
            <textarea
              value={text}
              onChange={(e) => setText(e.target.value)}
              rows={2}
              maxLength={MAX_CHARS}
              disabled={busy}
              placeholder="For example: make section 3 more detailed"
              className="block w-full max-w-[68ch] resize-none border-0 border-b border-ink/20 bg-transparent pb-2 leading-relaxed transition-colors placeholder:text-slate hover:border-ink/40 focus:border-ember disabled:opacity-60"
            />
          </label>
          <div className="mt-3 flex flex-wrap items-center gap-x-6 gap-y-2">
            <button type="submit" className="link-line" disabled={busy || !text.trim()}>
              {view.state === "planning" ? "Working out the plan…" : "Plan the change"} <span className="arrow" aria-hidden>→</span>
            </button>
            {view.state === "idle" && <span className="text-sm text-slate">Try:</span>}
            {view.state === "idle" &&
              EXAMPLES.map((example) => (
                <button key={example} type="button" className="text-sm text-slate underline-offset-2 hover:text-ink hover:underline" onClick={() => setText(example)}>
                  {example}
                </button>
              ))}
          </div>
          {view.state === "idle" && !note && (
            <p className="mt-2 max-w-[60ch] text-sm text-slate">
              Only the sections the change touches are rewritten; the rest stays exactly as it is. You see the plan before anything changes.
            </p>
          )}
          {view.state === "planning" && (
            <p role="status" aria-live="polite" className="mt-2 text-sm text-slate">
              Reading your request against the report. This takes a few seconds.
            </p>
          )}
        </form>
      )}

      {(view.state === "plan" || view.state === "applying" || view.state === "cancelling") && (
        <div className="mt-4 max-w-[68ch]">
          {view.plan && (
            <p className="text-sm text-slate">
              The plan for <span className="text-ink">“{view.plan.request_text}”</span>:
            </p>
          )}
          <ul className="mt-3 space-y-2">
            {(view.plan?.actions ?? []).map((action, i) => (
              <li key={i} className="grid grid-cols-[1.5rem_1fr] gap-2 leading-relaxed">
                <span className="tabular-nums text-ember-text">{i + 1}.</span>
                <span>
                  {describe(action, report)}
                  {action.instructions && <span className="block text-sm text-slate">{action.instructions}</span>}
                </span>
              </li>
            ))}
          </ul>
          {view.state === "plan" && (
            <div className="mt-5 flex flex-wrap items-center gap-4">
              <button type="button" className="btn-ink" onClick={() => apply(view.plan)}>
                Apply the change <span aria-hidden>→</span>
              </button>
              <button type="button" className="btn-ghost" onClick={() => drop(view.plan)}>
                Don&rsquo;t change
              </button>
            </div>
          )}
          {view.state === "applying" && (
            <p role="status" aria-live="polite" className="mt-4 text-sm text-slate">
              Rewriting{view.total ? ` (${Math.min(view.done, view.total)} of ${view.total} done)` : ""}. New research can take a minute or two; the
              report below updates when it is finished.
            </p>
          )}
          {view.state === "cancelling" && (
            <p role="status" className="mt-4 text-sm text-slate">
              Dropping the plan…
            </p>
          )}
        </div>
      )}

      {note && (
        <p role="status" className="mt-3 max-w-[68ch] text-sm text-ink">
          {note}
        </p>
      )}
      {problem && (
        <p role="alert" className="mt-3 max-w-[68ch] text-sm text-ember-text">
          {problem}
        </p>
      )}
    </section>
  );
}
