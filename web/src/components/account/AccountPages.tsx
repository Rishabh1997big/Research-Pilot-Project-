"use client";

/** The account page (G9) and "My reports & chats" (docs/ACCOUNTS.md). */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ACCOUNT_CHANGED, AuthShell, Field, Notice, Problem, messageOf } from "@/components/account/AccountKit";
import {
  changePassword,
  currentUser,
  deleteAccount,
  getLibrary,
  renameMe,
  signOutEverywhere,
  type Library,
  type User,
} from "@/lib/api";

function when(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

const STATUS: Record<string, string> = {
  completed: "Finished",
  completed_with_warnings: "Finished",
  awaiting_outline: "Waiting for your outline",
  interrupted: "Interrupted",
  failed: "Failed",
  cancelled: "Cancelled",
  refused: "Not researched",
  needs_clarification: "Needs a clearer topic",
};

/* ---------------------------------------------------------------- account page */

export function AccountPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);

  useEffect(() => {
    currentUser()
      .then((u) => (u ? setUser(u) : router.replace("/signin?next=/account")))
      .catch(() => router.replace("/signin?next=/account"));
  }, [router]);

  if (!user) {
    return (
      <AuthShell eyebrow="Account" title="Your account">
        <Notice>Loading…</Notice>
      </AuthShell>
    );
  }
  return (
    <AuthShell
      eyebrow="Account"
      title={<>Hello, <em className="text-ember">{user.name.replace(/[.!?]+$/, "")}</em>.</>}
      intro={
        <p>
          Signed in as {user.email}.{" "}
          <Link href="/library" className="link-line text-ink">
            My reports &amp; chats
          </Link>
        </p>
      }
    >
      <div className="space-y-16">
        <NameForm user={user} onSaved={setUser} />
        <PasswordForm />
        <SignOutEverywhere />
        <DeleteAccount />
      </div>
    </AuthShell>
  );
}

function NameForm({ user, onSaved }: { user: User; onSaved: (u: User) => void }) {
  const [name, setName] = useState(user.name);
  const [state, setState] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <form
      className="space-y-6"
      aria-labelledby="name-title"
      onSubmit={async (event) => {
        event.preventDefault();
        setProblem(null);
        try {
          onSaved(await renameMe(name));
          window.dispatchEvent(new Event(ACCOUNT_CHANGED)); // the header menu shows the new name at once
          setState("Saved.");
        } catch (error) {
          setProblem(messageOf(error));
        }
      }}
    >
      <h2 id="name-title" className="display text-2xl">
        Name
      </h2>
      <Field label="Your name" autoComplete="name" required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
      {problem && <Problem>{problem}</Problem>}
      {state && <Notice>{state}</Notice>}
      <button type="submit" className="btn-ghost">
        Save name
      </button>
    </form>
  );
}

function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [state, setState] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <form
      className="space-y-6"
      aria-labelledby="password-title"
      onSubmit={async (event) => {
        event.preventDefault();
        setProblem(null);
        setState(null);
        try {
          await changePassword(current, next);
          setCurrent("");
          setNext("");
          setState("Your password is changed. Every other device was signed out.");
        } catch (error) {
          setProblem(messageOf(error));
        }
      }}
    >
      <h2 id="password-title" className="display text-2xl">
        Password
      </h2>
      <Field label="Current password" type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
      <Field
        label="New password"
        type="password"
        autoComplete="new-password"
        required
        minLength={8}
        maxLength={200}
        hint="At least 8 characters. Not a common password, and not your email name."
        value={next}
        onChange={(e) => setNext(e.target.value)}
      />
      {problem && <Problem>{problem}</Problem>}
      {state && <Notice>{state}</Notice>}
      <button type="submit" className="btn-ghost">
        Change password
      </button>
    </form>
  );
}

function SignOutEverywhere() {
  const router = useRouter();
  return (
    <section className="space-y-4" aria-labelledby="everywhere-title">
      <h2 id="everywhere-title" className="display text-2xl">
        Devices
      </h2>
      <p className="text-slate">Signed in somewhere you no longer use? Sign out on every device, this one included.</p>
      <button
        type="button"
        className="btn-ghost"
        onClick={async () => {
          await signOutEverywhere().catch(() => undefined);
          router.replace("/signin");
        }}
      >
        Sign out everywhere
      </button>
    </section>
  );
}

function DeleteAccount() {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <form
      className="space-y-6 border-t border-ember pt-8"
      aria-labelledby="delete-title"
      onSubmit={async (event) => {
        event.preventDefault();
        setBusy(true);
        setProblem(null);
        try {
          await deleteAccount(password);
          router.replace("/");
        } catch (error) {
          setProblem(messageOf(error));
        } finally {
          setBusy(false);
        }
      }}
    >
      <h2 id="delete-title" className="display text-2xl">
        Delete account
      </h2>
      <p className="text-slate">
        This deletes your account, every report you made and every chat, for good. It cannot be undone.
      </p>
      <Field label="Your password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
      <Field label='Type "delete" to confirm' required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
      {problem && <Problem>{problem}</Problem>}
      <button type="submit" className="btn-ink" disabled={busy || confirm.trim().toLowerCase() !== "delete"}>
        {busy ? "Deleting…" : "Delete my account and data"}
      </button>
    </form>
  );
}

/* ---------------------------------------------------------------- my reports & chats */

export function LibraryPage() {
  const [library, setLibrary] = useState<Library | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    getLibrary()
      .then(setLibrary)
      .catch((error) => setProblem(messageOf(error)));
  }, []);

  const withMessages = (chats: Library["other_chats"]) => chats.filter((c) => c.message_count > 0);

  const list =
    library && library.reports.length > 0 ? (
      <ol className="mt-16 divide-y divide-ink/10 border-t border-ink/10">
        {library.reports.map((report) => {
          const chats = withMessages(report.chats);
          return (
            <li key={report.run_id} className="grid gap-4 py-8 md:grid-cols-12">
              <div className="md:col-span-7">
                <Link
                  href={`/app?run=${encodeURIComponent(report.run_id)}`}
                  className="display text-[clamp(1.4rem,2.4vw,2rem)] hover:text-ember-text"
                >
                  {report.topic}
                </Link>
                <p className="mt-2 text-sm text-slate">
                  {when(report.created_at)} · {STATUS[report.status] ?? "Being written"}
                </p>
              </div>
              <div className="md:col-span-5">
                {chats.length === 0 ? (
                  <p className="text-sm text-slate">No chats yet.</p>
                ) : (
                  <ul className="space-y-2 text-sm">
                    {chats.map((chat) => (
                      <li key={chat.id}>
                        <Link
                          href={`/app?run=${encodeURIComponent(report.run_id)}&chat=${encodeURIComponent(chat.id)}`}
                          className="link-line"
                        >
                          {chat.title}
                        </Link>
                        <span className="text-slate">
                          {" "}
                          · {chat.message_count} messages · {when(chat.updated_at)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    ) : null;

  return (
    <AuthShell
      eyebrow="My reports & chats"
      title={<>Everything you <em className="text-ember">asked</em>.</>}
      intro={
        <p>
          Every report you started, newest first, with the chats about it.{" "}
          <Link href="/app" className="link-line text-ink">
            Start a new report <span aria-hidden>→</span>
          </Link>
        </p>
      }
      below={list}
    >
      {problem && <Problem>{problem}</Problem>}
      {!library && !problem && <Notice>Loading…</Notice>}
      {library && library.reports.length === 0 && (
        <Notice>
          No reports yet.{" "}
          <Link href="/app" className="link-line text-ink">
            Start your first one
          </Link>
        </Notice>
      )}
    </AuthShell>
  );
}
