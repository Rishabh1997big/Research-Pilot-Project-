/**
 * The ResearchPilot API, as the browser uses it (through the /api proxy route). A TypeScript copy of what the
 * Streamlit UI does in ui/api_client.py: the same endpoints, the same outline rules and the same error format
 * ({"detail": {"code", "message"}}). Nothing here changes the backend.
 */

export type Section = { id?: string; title: string; goal: string; subtopics: string[] };
export type Progress = {
  status: string;
  done: number;
  total: number;
  problem: string | null;
  interrupted: boolean;
  ready: { section_id: string; title: string; status: string; preview: string }[];
};
export type ReportSource = { id: number; url: string; title?: string; domain?: string };
export type ReportSection = { section_id: string; index: number; title: string; text: string; status?: string };
export type Report = {
  report_id: string;
  title: string;
  sections: ReportSection[];
  sources: ReportSource[];
  warnings?: string[];
  version?: number; // 1 for the first report; each applied change request adds one
};
export type ChatSource = { number: number | null; section: string; urls: string[] };
export type ChatCitation = { number: number; title: string; url: string };
export type ChatAnswer = { answer: string; sources: ChatSource[]; citations: ChatCitation[] };

export const MIN_SECTIONS = 3;
export const MAX_SECTIONS = 8;
export const MAX_TITLE_CHARS = 70;
export const MIN_SUBTOPICS = 1;
export const MAX_SUBTOPICS = 6;

const ENDED = new Set(["completed", "completed_with_warnings", "failed", "cancelled", "refused", "needs_clarification"]);
export const FINISHED = new Set(["completed", "completed_with_warnings"]);
const INTERRUPTED = "interrupted";
export const INTERRUPTED_MESSAGE =
  "The server restarted while this report was being written. Your progress is saved: press Resume to continue.";
const PLAN_TIMEOUT_MS = 300_000;
const POLL_MS = 1000;

export class ApiError extends Error {
  constructor(
    message: string,
    public code: string | null = null,
    public suggestions: string[] = [],
  ) {
    super(message);
  }
}
export class OutlineRejected extends Error {
  constructor(public problems: string[]) {
    super(problems.join(" "));
  }
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// eslint-disable-next-line @typescript-eslint/no-explicit-any
async function request(method: string, path: string, body?: unknown): Promise<any> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? undefined : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("The research server is not reachable. Start it with: uv run uvicorn app.api.main:app", "E_UNREACHABLE");
  }
  const text = await response.text();
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let data: any = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    if (response.ok) throw new ApiError("The server sent an answer the app could not read.");
  }
  if (!response.ok) {
    const detail = data?.detail;
    if (detail && typeof detail === "object" && !Array.isArray(detail) && detail.message) {
      throw new ApiError(String(detail.message), detail.code ?? null);
    }
    if (Array.isArray(detail)) throw new ApiError("The request was not accepted. Please check what you entered.", "E_INVALID_INPUT");
    throw new ApiError(`The server could not do that (HTTP ${response.status}). Please try again.`);
  }
  return data;
}

/* ---- H1 to H4: download the report as a file ---- */

export const DOWNLOAD_FORMATS = [
  { format: "pdf", label: "PDF" },
  { format: "docx", label: "Word" },
  { format: "md", label: "Markdown" },
] as const;
export type DownloadFormat = (typeof DOWNLOAD_FORMATS)[number]["format"];

/** Fetches the file (owner-only when accounts are on) and hands it to the browser under the server's file name. */
export async function downloadReport(runId: string, format: DownloadFormat): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`/api/research/${encodeURIComponent(runId)}/report/download?format=${format}`);
  } catch {
    throw new ApiError("The research server is not reachable. Start it with: uv run uvicorn app.api.main:app", "E_UNREACHABLE");
  }
  if (!response.ok) {
    const detail = await response.json().then((data) => data?.detail, () => null);
    if (detail && typeof detail === "object" && detail.message) throw new ApiError(String(detail.message), detail.code ?? null);
    throw new ApiError(`The download could not be made (HTTP ${response.status}). Please try again.`);
  }
  const blob = await response.blob();
  const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "")?.[1] ?? `report.${format}`;
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/* ---- D9: the analysis (sentiment and recommendations; format in docs/ANALYSIS.md) ---- */

export type SentimentLabel = "positive" | "neutral" | "negative" | "mixed" | "insufficient";
export type SectionSentiment = {
  section_id: string;
  label: SentimentLabel;
  confidence: number;
  justification: string;
  evidence_source_ids: number[];
};
export type SourceSentiment = { source_id: number; label: SentimentLabel; justification: string; section_ids: string[] };
export type RecommendationKind = "takeaway" | "opportunity" | "risk" | "next_step";
export type Recommendation = { kind: RecommendationKind; text: string; section_ids: string[]; source_ids: number[] };
export type Analysis = {
  report_id: string;
  report_version: number | null;
  report_hash: string;
  overall: SectionSentiment;
  sections: SectionSentiment[];
  sources: SourceSentiment[];
  recommendations: Recommendation[];
  warnings: string[];
  model: string;
  created_at: string;
};
export type AnalysisStatus = { status: "running" | "done" | "failed"; analysis: Analysis | null; stale: boolean; message: string | null };

/** Starts an analysis in the background (owner-only when accounts are on). */
export const runAnalysis = (reportId: string): Promise<{ status: string }> =>
  request("POST", `/analysis/${encodeURIComponent(reportId)}`);

/** The analysis of a report and whether it is still running; null when the report has never been analysed. */
export async function getAnalysis(reportId: string): Promise<AnalysisStatus | null> {
  try {
    return await request("GET", `/analysis/${encodeURIComponent(reportId)}`);
  } catch (error) {
    if (error instanceof ApiError && error.code === "E_ANALYSIS_NOT_FOUND") return null;
    throw error;
  }
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const toSection = (item: any): Section => ({
  id: item.section_id,
  title: item.title ?? "",
  goal: item.goal ?? "",
  subtopics: [...(item.subtopics ?? [])],
});
const toApiSection = (s: Section) =>
  s.id ? { section_id: s.id, title: s.title, goal: s.goal, subtopics: s.subtopics } : { title: s.title, goal: s.goal, subtopics: s.subtopics };

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function problemWith(status: any): string {
  if (status.status === "needs_clarification") return "This topic is too broad or unclear to research well. Pick a narrower one below, or reword it.";
  if (status.error) return String(status.error.message || "The research could not be completed.");
  if (status.status === "cancelled") return "The research was cancelled.";
  return "The research could not be completed. Please try again.";
}

/** What is wrong with an outline, in plain words (the API's own rules), so it is shown before sending. */
export function outlineProblems(sections: Section[]): string[] {
  const problems: string[] = [];
  if (sections.length < MIN_SECTIONS) problems.push(`The outline needs at least ${MIN_SECTIONS} sections; it has ${sections.length}.`);
  if (sections.length > MAX_SECTIONS) problems.push(`The outline can have at most ${MAX_SECTIONS} sections; it has ${sections.length}.`);
  const seen = new Set<string>();
  sections.forEach((s, i) => {
    const n = i + 1;
    const title = s.title.split(/\s+/).filter(Boolean).join(" ");
    if (!title) problems.push(`Section ${n} needs a title.`);
    if (title.length > MAX_TITLE_CHARS) problems.push(`Section ${n}'s title is longer than ${MAX_TITLE_CHARS} characters.`);
    if (title && seen.has(title.toLowerCase())) problems.push(`Two sections are called '${title}'; give each its own title.`);
    seen.add(title.toLowerCase());
    if (!s.goal.trim()) problems.push(`Section ${n} (${title || "untitled"}) needs a goal: what it must answer.`);
    if (s.subtopics.length < MIN_SUBTOPICS || s.subtopics.length > MAX_SUBTOPICS)
      problems.push(`Section ${n} (${title || "untitled"}) needs ${MIN_SUBTOPICS} to ${MAX_SUBTOPICS} subtopics.`);
  });
  return problems;
}

/** Send a topic and wait for the planned outline (the run then waits for approval). `onStarted` gets the run id at
 * once, so the live activity can be shown while the outline is being planned. */
export async function startResearch(
  topic: string,
  onStarted?: (runId: string) => void,
): Promise<{ runId: string; sections: Section[] }> {
  const started = await request("POST", "/research", { topic });
  onStarted?.(started.run_id);
  const deadline = Date.now() + PLAN_TIMEOUT_MS;
  for (;;) {
    const status = await request("GET", `/research/${started.run_id}`);
    if (status.status === "awaiting_outline") return { runId: status.run_id, sections: (status.outline ?? []).map(toSection) };
    if (status.status === INTERRUPTED) throw new ApiError("The server restarted while planning. Please start the research again.", "E_INTERRUPTED");
    if (ENDED.has(status.status)) {
      const suggestions = ((status.pending?.suggestions ?? []) as unknown[]).map(String).filter((s) => s.trim()).slice(0, 3);
      throw new ApiError(problemWith(status), status.error?.code ?? null, suggestions);
    }
    if (Date.now() >= deadline) throw new ApiError("This is taking longer than expected. Please try again in a moment.", "E_TIMEOUT");
    await sleep(POLL_MS);
  }
}

/** Send the approved (possibly edited) outline; writing starts. */
export async function approveOutline(runId: string, sections: Section[]): Promise<void> {
  const problems = outlineProblems(sections);
  if (problems.length) throw new OutlineRejected(problems);
  await request("POST", `/research/${runId}/outline`, { action: "approve", outline: sections.map(toApiSection) });
  const deadline = Date.now() + 3000; // an outline the API rejects comes back as "awaiting_outline" with errors
  while (Date.now() < deadline) {
    const status = await request("GET", `/research/${runId}`);
    const errors = (status.pending?.errors ?? []) as unknown[];
    if (status.status === "awaiting_outline" && errors.length) throw new OutlineRejected(errors.map(String));
    if (status.status !== "researching") return;
    await sleep(200);
  }
}

export async function getProgress(runId: string): Promise<Progress> {
  const status = await request("GET", `/research/${runId}`);
  const progress = status.progress ?? {};
  const endedBadly = ENDED.has(status.status) && !FINISHED.has(status.status);
  return {
    status: status.status,
    done: progress.sections_done ?? 0,
    total: progress.sections_total ?? 0,
    problem: endedBadly ? problemWith(status) : null,
    interrupted: status.status === INTERRUPTED,
    ready: status.sections_ready ?? [],
  };
}

const BEING_WRITTEN = new Set(["queued", "triaging", "planning", "researching", "verifying", "applying_changes", INTERRUPTED]);

/** A run's topic and outline, and whether it is still being written (or was interrupted by a server restart), so
 * /app?run=<id> can reopen the writing screen after a page reload. */
export async function getRun(runId: string): Promise<{ status: string; topic: string; sections: Section[]; writing: boolean }> {
  const status = await request("GET", `/research/${runId}`);
  const sections = ((status.outline ?? []) as unknown[]).map(toSection);
  return { status: status.status, topic: status.topic ?? "", sections, writing: BEING_WRITTEN.has(status.status) && sections.length > 0 };
}

export const resumeResearch = (runId: string) => request("POST", `/research/${runId}/resume`);
export const cancelResearch = (runId: string) => request("POST", `/research/${runId}/cancel`);
export const getReport = (runId: string): Promise<Report> => request("GET", `/research/${runId}/report`);

/* ---- change requests on a finished report (RA13: only the affected sections are redone) ---- */

export type ChangeAction = {
  type: string; // add_section, expand_section, shorten_section, replace_sources, remove_section, reorder_sections
  section_id: string | null;
  title: string;
  instructions: string;
  position: number | null;
};
export type ChangePlan = { request_text: string; actions: ChangeAction[]; affected_section_ids: string[] };
/** What the server made of a change request: a plan to confirm, a question or refusal to show, or already applied
 * (when the server is set not to ask for confirmation). */
export type ChangeOutcome = { kind: "plan"; plan: ChangePlan } | { kind: "message"; message: string } | { kind: "applied" };

const CHANGE_WORKING = new Set(["applying_changes", "researching", "verifying", "queued"]);

/** Wait until the server has finished its part of a change (planning it, or applying it). */
async function settleChange(runId: string, onProgress?: (done: number, total: number) => void): Promise<ChangeOutcome> {
  const deadline = Date.now() + PLAN_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const status = await request("GET", `/research/${runId}`);
    if (status.status === "awaiting_change_confirmation" && status.pending?.plan) {
      return { kind: "plan", plan: status.pending.plan as ChangePlan };
    }
    if (FINISHED.has(status.status)) {
      const pending = status.pending;
      if (pending && (pending.type === "clarify" || pending.type === "unsupported") && pending.message) {
        return { kind: "message", message: String(pending.message) };
      }
      if (status.error?.message) return { kind: "message", message: String(status.error.message) };
      return { kind: "applied" };
    }
    if (status.status === INTERRUPTED) throw new ApiError(INTERRUPTED_MESSAGE, "E_INTERRUPTED");
    if (!CHANGE_WORKING.has(status.status)) throw new ApiError(problemWith(status), status.error?.code ?? null);
    onProgress?.(status.progress?.sections_done ?? 0, status.progress?.sections_total ?? 0);
    await sleep(POLL_MS);
  }
  throw new ApiError("The change is taking longer than expected. Reload the page in a minute to see the result.");
}

/** A change already under way when the report is opened (after a page reload): a plan waiting for the person, or
 * sections being rewritten. Null when there is none. */
export async function changeUnderWay(runId: string): Promise<{ kind: "plan"; plan: ChangePlan } | { kind: "applying" } | null> {
  const status = await request("GET", `/research/${runId}`);
  if (status.status === "awaiting_change_confirmation" && status.pending?.plan) return { kind: "plan", plan: status.pending.plan as ChangePlan };
  if (status.status === "applying_changes") return { kind: "applying" };
  return null;
}

/** Wait for a change that is already being applied (after a page reload). */
export const followChange = (runId: string, onProgress?: (done: number, total: number) => void) => settleChange(runId, onProgress);

/** Ask for a change ("make section 3 more detailed"). Resolves once the server has planned it. */
export async function requestChange(runId: string, text: string): Promise<ChangeOutcome> {
  await request("POST", `/research/${runId}/changes`, { text });
  return settleChange(runId);
}

/** Confirm (apply) or drop the planned change. Applying resolves once the affected sections are rewritten. */
export async function confirmChange(
  runId: string,
  confirm: boolean,
  onProgress?: (done: number, total: number) => void,
): Promise<ChangeOutcome> {
  await request("POST", `/research/${runId}/changes/confirm`, { confirm });
  return settleChange(runId, onProgress);
}

/** Makes sure the chatbot has this report, so questions about it can be answered. Creates no chat. */
export async function prepareChat(runId: string, report: Pick<Report, "report_id">): Promise<void> {
  try {
    await request("GET", `/reports/${report.report_id}`);
  } catch (error) {
    if (!(error instanceof ApiError) || error.code !== "E_REPORT_NOT_FOUND") throw error;
    await request("POST", `/research/${runId}/kb`); // never delivered (or delivery failed): do it now
  }
}

/** Creates a chat about this report and returns its session id. Called with the first question, so opening a report
 * without asking anything leaves no empty chat behind. */
export async function createChat(report: Pick<Report, "report_id" | "title">): Promise<string> {
  const session = await request("POST", "/sessions", { title: String(report.title ?? "Report chat").slice(0, 80), report_id: report.report_id });
  return String(session.id);
}

/** Start a chat about this report; makes sure the chatbot has the report first. Returns the session id. */
export async function openChat(runId: string, report: Report): Promise<string> {
  await prepareChat(runId, report);
  return createChat(report);
}

export async function ask(sessionId: string, question: string): Promise<ChatAnswer> {
  const turn = await request("POST", `/sessions/${sessionId}/messages`, { content: question });
  const message = turn.assistant_message;
  return {
    answer: message.content,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    sources: (message.sources ?? []).map((s: any) => ({ number: s.number ?? null, section: s.section ?? "", urls: s.urls ?? [] })),
    // the report's own source numbers used in `answer` as [n] (C1); empty for older answers, which show [E#] sources
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    citations: (message.citations ?? []).map((c: any) => ({ number: c.number, title: c.title ?? "", url: c.url ?? "" })),
  };
}


/** One progress event of a run, as the API streams it (GET /research/{id}/events, Server-Sent Events). */
export type RunEvent = { seq: number; type: string; data: Record<string, unknown> };

const EVENT_TYPES = [
  "run_started", "triage_done", "outline_ready", "outline_approved", "section_started", "search_done", "page_read",
  "section_written", "verify_started", "verify_done", "report_ready", "kb_delivered", "warning", "error", "done",
];

/** Follow a run's live events. The browser reconnects by itself after a drop (resuming after the last event it saw).
 * Returns a function that stops listening. */
export function followEvents(runId: string, onEvent: (event: RunEvent) => void): () => void {
  const source = new EventSource(`/api/research/${runId}/events`);
  const handle = (type: string) => (message: MessageEvent) => {
    let data: Record<string, unknown> = {};
    try {
      data = JSON.parse(message.data);
    } catch {
      /* a keep-alive or a line it cannot read: ignored */
    }
    onEvent({ seq: Number(message.lastEventId) || 0, type, data });
    if (type === "done") source.close();
  };
  EVENT_TYPES.forEach((type) => source.addEventListener(type, handle(type) as EventListener));
  return () => source.close();
}

/* ---------------------------------------------------------------- accounts (docs/ACCOUNTS.md) */

export type User = { id: string; username: string; created_at: string };
export type LibraryChat = { id: string; title: string; updated_at: string; message_count: number; report_id: string | null };
export type LibraryReport = {
  run_id: string;
  topic: string;
  status: string;
  created_at: string;
  updated_at: string;
  in_chat: boolean;
  chats: LibraryChat[];
};
export type Library = { reports: LibraryReport[]; other_chats: LibraryChat[] };

/** Whether reports and chats need an account (ACCOUNTS_REQUIRED on the API). Off: the app works without signing in. */
export async function accountsRequired(): Promise<boolean> {
  try {
    return Boolean((await request("GET", "/auth/config")).accounts_required);
  } catch {
    return false;
  }
}

/** The signed-in user, or null. */
export async function currentUser(): Promise<User | null> {
  try {
    return (await request("GET", "/auth/me")).user as User;
  } catch (error) {
    if (error instanceof ApiError && error.code === "E_UNAUTHORIZED") return null;
    throw error;
  }
}

export const signUp = async (username: string, password: string): Promise<User> =>
  (await request("POST", "/auth/signup", { username, password })).user;
export const signIn = async (username: string, password: string, remember: boolean): Promise<User> =>
  (await request("POST", "/auth/signin", { username, password, remember })).user;
export const signOut = () => request("POST", "/auth/signout");
export const signOutEverywhere = () => request("POST", "/auth/signout-all");
export const changePassword = (currentPassword: string, newPassword: string) =>
  request("POST", "/auth/change-password", { current_password: currentPassword, new_password: newPassword });
export const deleteAccount = (password: string) => request("DELETE", "/account", { password });
export const getLibrary = (): Promise<Library> => request("GET", "/account/library");

/** An earlier chat with its messages (to carry on from the library). */
export async function getChat(sessionId: string): Promise<{ id: string; report_id: string | null; messages: ChatMessageData[] }> {
  const session = await request("GET", `/sessions/${sessionId}`);
  return {
    id: String(session.id),
    report_id: session.report_id ?? null,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    messages: (session.messages ?? []).map((m: any) => ({
      role: m.role === "user" ? "user" : "assistant",
      content: String(m.content ?? ""),
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      sources: (m.sources ?? []).map((s: any) => ({ number: s.number ?? null, section: s.section ?? "", urls: s.urls ?? [] })),
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      citations: (m.citations ?? []).map((c: any) => ({ number: c.number, title: c.title ?? "", url: c.url ?? "" })),
    })),
  };
}
export type ChatMessageData = { role: "user" | "assistant"; content: string; sources: ChatSource[]; citations: ChatCitation[] };
