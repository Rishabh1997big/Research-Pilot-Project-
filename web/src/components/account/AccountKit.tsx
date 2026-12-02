"use client";

/**
 * Shared pieces of the account pages (docs/ACCOUNTS.md): the page frame, form fields, the header menu and the guard.
 * With accounts switched off on the API (ACCOUNTS_REQUIRED=false) the menu shows nothing and the guard lets everyone
 * in, so the app looks and works exactly as before.
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useState } from "react";
import { accountsRequired, currentUser, signOut, type User } from "@/lib/api";

/** The frame of an account page: the same header and type scale as the app. */
export function AuthShell({
  eyebrow,
  title,
  intro,
  children,
  below,
}: {
  eyebrow: string;
  title: React.ReactNode;
  intro?: React.ReactNode;
  children: React.ReactNode;
  below?: React.ReactNode;
}) {
  return (
    <div className="min-h-[100svh]">
      <header className="flex items-center justify-between border-b border-ink/10 px-6 py-4 md:px-12">
        <Link href="/" className="link-line display text-xl">
          ResearchPilot
        </Link>
        <AccountMenu />
      </header>
      <main className="px-6 pb-24 md:px-12">
        <section className="grid gap-12 pt-[10vh] md:grid-cols-12">
          <div className="md:col-span-6">
            <p className="eyebrow text-slate">{eyebrow}</p>
            <h1 className="display mt-6 text-[clamp(2.6rem,6vw,5.5rem)]">{title}</h1>
            {intro && <div className="mt-8 max-w-[46ch] text-lg leading-relaxed text-slate">{intro}</div>}
          </div>
          <div className="md:col-span-5 md:col-start-8 md:pt-4">{children}</div>
        </section>
        {below}
      </main>
    </div>
  );
}

/** A labelled text field in the app's style (a line under the text, ember when focused). */
export function Field({
  label,
  hint,
  ...input
}: { label: string; hint?: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  const hintId = useId();
  return (
    <div>
      <label className="block">
        <span className="eyebrow text-slate">{label}</span>
        <input
          {...input}
          aria-describedby={hint ? hintId : undefined}
          className="mt-3 block w-full border-0 border-b border-ink/30 bg-transparent pb-3 text-lg transition-colors placeholder:text-slate hover:border-ink focus:border-ember disabled:opacity-50"
        />
      </label>
      {hint && (
        <p id={hintId} className="mt-2 text-sm text-slate">
          {hint}
        </p>
      )}
    </div>
  );
}

export function Problem({ children }: { children: React.ReactNode }) {
  return (
    <p className="border-t border-ember pt-3" role="alert">
      {children}
    </p>
  );
}

export function Notice({ children }: { children: React.ReactNode }) {
  return (
    <div className="border-t border-ink/20 pt-3 text-slate" role="status">
      {children}
    </div>
  );
}

/** The message of an error from the API, in plain words. */
export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** "Where to go after signing in": ?next=/path on this site only (never another website). */
export function nextPath(fallback = "/app"): string {
  if (typeof window === "undefined") return fallback;
  const next = new URLSearchParams(window.location.search).get("next") ?? "";
  return next.startsWith("/") && !next.startsWith("//") ? next : fallback;
}

/** The signed-in person's name with links, for headers. With accounts off: only a "History" link (every report and
 * its chats, /library), so earlier research can be found again. */
export function AccountMenu() {
  const router = useRouter();
  const [state, setState] = useState<{ required: boolean; user: User | null } | null>(null);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      const required = await accountsRequired();
      const user = required ? await currentUser().catch(() => null) : null;
      if (alive) setState({ required, user });
    };
    void load();
    return () => {
      alive = false;
    };
  }, []);

  if (!state) return null;
  if (!state.required) {
    return (
      <nav className="flex items-center text-sm" aria-label="History">
        <Link href="/library" className="link-line">
          History
        </Link>
      </nav>
    );
  }
  if (!state.user) {
    return (
      <nav className="flex items-center gap-6 text-sm" aria-label="Account">
        <Link href="/signin" className="link-line">
          Sign in
        </Link>
        <Link href="/signup" className="link-line">
          Sign up
        </Link>
      </nav>
    );
  }
  return (
    <nav className="flex items-center gap-5 text-sm md:gap-7" aria-label="Account">
      <Link href="/library" className="link-line">
        My reports &amp; chats
      </Link>
      <Link href="/account" className="link-line hidden sm:inline">
        {state.user.username}
      </Link>
      <button
        type="button"
        className="link-line cursor-pointer"
        onClick={async () => {
          await signOut().catch(() => undefined);
          router.replace("/");
          router.refresh();
        }}
      >
        Sign out
      </button>
    </nav>
  );
}

/**
 * Lets the page in when accounts are off, or when someone is signed in; otherwise sends them to Sign in and back here
 * afterwards. The API refuses signed-out requests anyway: this only spares people a page that cannot load.
 */
export function RequireAccount({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      if (await accountsRequired()) {
        const user = await currentUser().catch(() => null);
        if (!user) {
          const here = window.location.pathname + window.location.search;
          router.replace(`/signin?next=${encodeURIComponent(here)}`);
          return;
        }
      }
      if (alive) setReady(true);
    })();
    return () => {
      alive = false;
    };
  }, [router]);

  if (!ready) {
    return (
      <p className="px-6 pt-[20vh] text-slate md:px-12" role="status">
        Loading…
      </p>
    );
  }
  return <>{children}</>;
}
