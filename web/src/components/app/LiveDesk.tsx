"use client";

import { useEffect, useMemo, useState } from "react";
import { followEvents, type RunEvent } from "@/lib/api";

/** "On the desk": what the research is doing right now, from the run's real progress events (never simulated).
 * A live status line, counters, the latest activity, an elapsed clock and rotating facts about how it works. */

// True facts about how a report is made (measured on real runs), shown while you wait.
const FACTS = [
  "Every sentence must name the page it came from. Sentences that cannot are removed, not softened.",
  "The search started while you were reading the outline, so the first pages are often ready before you approve.",
  "Numbers are copied exactly as written, then checked: a figure that is not in its source is dropped.",
  "A second pass reads every claim against its source. Across our measured runs, 98% held up.",
  "Sites that ask not to be read (robots.txt) are skipped, even when their pages would help.",
  "When a page blocks downloads, the search provider's own copy can stand in, after the same quality checks.",
  "Dozens of pages are read for a report and around a dozen are kept as sources.",
  "When it is done, ask the report chat: “do the sources disagree?”",
];

const SKIP_REASONS: Record<string, string> = {
  robots: "asked not to be read",
  paywall: "behind a paywall",
  blocked: "blocked the reader",
  timeout: "too slow",
  too_large: "too large",
  empty: "no readable text",
  unsupported_type: "not a web page",
  unsupported_language: "not in English",
  http_error: "did not load",
  unsafe_url: "not a public address",
  error: "could not be read",
};

type Line = { id: number; text: string; tone: "plain" | "done" | "skip" };
type Desk = {
  status: string;
  read: number;
  skipped: number;
  sites: Set<string>;
  searches: number;
  claims: number | null;
  supported: number | null;
  lines: Line[];
  done: boolean;
};

const site = (url: unknown) => {
  try {
    return new URL(String(url)).hostname.replace(/^www\./, "");
  } catch {
    return "a page";
  }
};

function apply(desk: Desk, event: RunEvent, titles: Record<string, string>): Desk {
  const d = event.data;
  const title = titles[String(d.section_id ?? "")] ?? "a section";
  const next: Desk = { ...desk, lines: desk.lines };
  const add = (text: string, tone: Line["tone"] = "plain") => {
    next.lines = [{ id: event.seq || Date.now() + Math.random(), text, tone }, ...desk.lines].slice(0, 7);
  };
  switch (event.type) {
    case "run_started":
      next.status = "Checking the topic";
      add("Started the research");
      break;
    case "triage_done":
      next.status = d.verdict === "ok" ? "Drafting an outline" : "Looking at the topic";
      if (d.verdict === "ok") add("Topic checked: specific enough to research", "done");
      break;
    case "outline_ready":
      next.status = "The outline is ready for you";
      add(`Outline drafted: ${d.sections} sections`, "done");
      break;
    case "outline_approved":
      next.status = "Starting the sections";
      add("You approved the plan", "done");
      break;
    case "section_started":
      next.status = `Searching for “${title}”`;
      add(`Researching “${title}”`);
      break;
    case "search_done":
      next.searches = desk.searches + 1;
      next.status = `Choosing the best pages for “${title}”`;
      add(`Searched “${title}”: ${d.hits} results`);
      break;
    case "page_read": {
      const where = site(d.url);
      if (d.status === "ok") {
        next.read = desk.read + 1;
        next.sites = new Set(desk.sites).add(where);
        next.status = `Reading ${where}`;
        add(`Read ${where}`);
      } else {
        next.skipped = desk.skipped + 1;
        add(`Skipped ${where}: ${SKIP_REASONS[String(d.status)] ?? "not usable"}`, "skip");
      }
      break;
    }
    case "section_written":
      if (d.status === "written" || d.status === "weak") add(`Wrote “${title}”`, "done");
      else if (d.status === "no_info") add(`Not enough reliable sources for “${title}”`, "skip");
      else add(`Could not write “${title}”`, "skip");
      next.status = "Writing, citing every claim";
      break;
    case "verify_started":
      next.status = "Checking every claim against its source";
      add("Checking every claim against its source");
      break;
    case "verify_done": {
      const summary = (d.summary ?? {}) as Record<string, number>;
      next.claims = summary.claims_total ?? null;
      next.supported = summary.supported ?? null;
      next.status = "Putting the report together";
      if (summary.claims_total) add(`Checked ${summary.claims_total} claims: ${summary.supported} fully supported`, "done");
      break;
    }
    case "report_ready":
      next.status = "Report ready";
      add("Report ready", "done");
      break;
    case "done":
      next.done = true;
      break;
  }
  return next;
}

const EMPTY: Desk = {
  status: "Getting started",
  read: 0,
  skipped: 0,
  sites: new Set(),
  searches: 0,
  claims: null,
  supported: null,
  lines: [],
  done: false,
};

export default function LiveDesk({
  runId,
  titles,
  compact = false,
}: {
  runId: string;
  titles: Record<string, string>;
  compact?: boolean;
}) {
  const [desk, setDesk] = useState<Desk>(EMPTY);
  const [seconds, setSeconds] = useState(0);
  const [fact, setFact] = useState(0);

  // the live events (replayed from the start, so a refresh or a reconnect never loses the counts)
  useEffect(() => {
    if (!runId) return;
    const seen = new Set<number>();
    return followEvents(runId, (event) => {
      if (event.seq && seen.has(event.seq)) return;
      seen.add(event.seq);
      setDesk((current) => apply(current, event, titles));
    });
  }, [runId, titles]);

  useEffect(() => {
    const tick = setInterval(() => setSeconds((s) => s + 1), 1000);
    const rotate = setInterval(() => setFact((f) => (f + 1) % FACTS.length), 7000);
    return () => {
      clearInterval(tick);
      clearInterval(rotate);
    };
  }, []);

  const clock = useMemo(() => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`, [seconds]);
  const counters = [
    { label: "pages read", value: desk.read },
    { label: "sites", value: desk.sites.size },
    { label: "searches", value: desk.searches },
    { label: "claims checked", value: desk.claims ?? 0 },
  ];

  return (
    <aside className="bg-ink p-6 text-paper md:p-8" aria-label="What the research is doing now">
      <div className="flex items-center justify-between">
        <p className="eyebrow text-paper/60">On the desk</p>
        <p className="tabular-nums text-sm text-paper/60" aria-label={`Elapsed ${clock}`}>
          {clock}
        </p>
      </div>

      {/* the status line, with the scanning lines that say "working" without a spinner */}
      <div className="mt-6 flex items-start gap-4" role="status" aria-live="polite">
        <span className={`scan mt-2 ${desk.done ? "is-done" : ""}`} aria-hidden>
          <i />
          <i />
          <i />
        </span>
        <p key={desk.status} className="desk-in display text-[clamp(1.4rem,2.2vw,2rem)] leading-[1.1]">
          {desk.status}
          {desk.done ? "" : "…"}
        </p>
      </div>

      {!compact && (
        <dl className="mt-8 grid grid-cols-4 gap-3 border-y border-paper/15 py-5">
          {counters.map((c) => (
            <div key={c.label}>
              <dd key={c.value} className="desk-in display text-3xl tabular-nums md:text-4xl">
                {c.value}
              </dd>
              <dt className="mt-1 text-xs leading-tight text-paper/60">{c.label}</dt>
            </div>
          ))}
        </dl>
      )}

      <ol className="mt-6 space-y-2.5 text-sm" aria-label="Latest activity">
        {desk.lines.length === 0 && <li className="text-paper/60">Waiting for the first step…</li>}
        {desk.lines.map((line, i) => (
          <li
            key={line.id}
            className={`desk-in flex gap-3 ${i === 0 ? "text-paper" : "text-paper/70"} ${line.tone === "skip" ? "text-paper/60" : ""}`}
          >
            <span className={`mt-[0.55em] h-px w-3 shrink-0 ${line.tone === "done" ? "bg-ember" : "bg-paper/40"}`} aria-hidden />
            <span>{line.text}</span>
          </li>
        ))}
      </ol>

      <div className="mt-8 border-t border-paper/15 pt-5">
        <p className="eyebrow text-paper/60">While you wait</p>
        <p key={fact} className="desk-in mt-3 min-h-[3.2em] leading-relaxed text-paper/85">
          {FACTS[fact]}
        </p>
        <p className="mt-4 text-xs text-paper/60">
          {compact ? "Planning usually takes 10 to 30 seconds." : "Most reports are written and checked in about a minute."}
        </p>
      </div>
    </aside>
  );
}
