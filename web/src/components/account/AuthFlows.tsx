"use client";

/** Sign in, sign up, email verification, forgot and reset password (docs/ACCOUNTS.md, G2-G5). */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { AuthShell, Field, Notice, Problem, messageOf, nextPath } from "@/components/account/AccountKit";
import {
  ApiError,
  forgotPassword,
  resendVerification,
  resetPassword,
  signIn,
  signUp,
  verifyEmail,
} from "@/lib/api";

const LOCAL_MAIL = "Running on your own computer? The email is saved as a file in data/outbox (the test mailbox).";

function tokenFromAddress(): string {
  return typeof window === "undefined" ? "" : (new URLSearchParams(window.location.search).get("token") ?? "");
}

/* ---------------------------------------------------------------- sign in */

export function SignInPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [unverified, setUnverified] = useState(false);
  const [resent, setResent] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    setUnverified(false);
    try {
      await signIn(email, password, remember);
      router.replace(nextPath());
    } catch (error) {
      setProblem(messageOf(error));
      setUnverified(error instanceof ApiError && error.code === "E_NOT_VERIFIED");
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell eyebrow="Account · Sign in" title={<>Welcome <em className="text-ember">back</em>.</>}>
      <form className="space-y-8" onSubmit={submit}>
        <Field label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field
          label="Password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <label className="flex min-h-11 cursor-pointer items-center gap-3 text-slate">
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} className="h-4 w-4 accent-ember" />
          Remember me for 30 days
        </label>
        {problem && <Problem>{problem}</Problem>}
        {unverified && (
          <button
            type="button"
            className="btn-ghost"
            onClick={async () => {
              await resendVerification(email).catch(() => undefined);
              setResent(true);
            }}
          >
            Send a new confirmation link
          </button>
        )}
        {resent && <Notice>We sent a new link if this email needs one. {LOCAL_MAIL}</Notice>}
        <button type="submit" className="btn-ink" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"} <span aria-hidden>→</span>
        </button>
        <p className="flex flex-wrap gap-x-8 gap-y-3 text-sm">
          <Link href="/forgot-password" className="link-line">
            Forgot your password?
          </Link>
          <Link href="/signup" className="link-line">
            No account yet? Sign up
          </Link>
        </p>
      </form>
    </AuthShell>
  );
}

/* ---------------------------------------------------------------- sign up */

export function SignUpPage() {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [sent, setSent] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      setSent((await signUp(name, email, password)).message);
    } catch (error) {
      setProblem(messageOf(error));
    } finally {
      setBusy(false);
    }
  };

  if (sent) {
    return (
      <AuthShell
        eyebrow="Account · Check your email"
        title={<>Check your <em className="text-ember">inbox</em>.</>}
        intro={<p>{sent} The link works for 24 hours.</p>}
      >
        <div className="space-y-6">
          <Notice>{LOCAL_MAIL}</Notice>
          <button type="button" className="btn-ghost" onClick={() => resendVerification(email).then(() => setSent(sent + " "))}>
            Send the link again
          </button>
          <p className="text-sm">
            <Link href="/signin" className="link-line">
              Already confirmed? Sign in
            </Link>
          </p>
        </div>
      </AuthShell>
    );
  }

  return (
    <AuthShell
      eyebrow="Account · Sign up"
      title={<>Your reports, <em className="text-ember">kept</em>.</>}
      intro={<p>An account keeps your reports and chats together, and private to you.</p>}
    >
      <form className="space-y-8" onSubmit={submit}>
        <Field label="Name" autoComplete="name" required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        <Field label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field
          label="Password"
          type="password"
          autoComplete="new-password"
          required
          minLength={8}
          maxLength={200}
          hint="At least 8 characters. Not a common password, and not your email name."
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        {problem && <Problem>{problem}</Problem>}
        <button type="submit" className="btn-ink" disabled={busy}>
          {busy ? "Creating your account…" : "Create account"} <span aria-hidden>→</span>
        </button>
        <p className="text-sm">
          <Link href="/signin" className="link-line">
            Already have an account? Sign in
          </Link>
        </p>
      </form>
    </AuthShell>
  );
}

/* ---------------------------------------------------------------- verify (the emailed link) */

export function VerifyPage() {
  const router = useRouter();
  const [state, setState] = useState<"checking" | "done" | "failed">("checking");
  const [problem, setProblem] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [resent, setResent] = useState(false);
  const once = useRef(false);

  useEffect(() => {
    // the link works once: React's development double-run must not use it up twice
    if (once.current) return;
    once.current = true;
    const token = tokenFromAddress();
    const attempt = token ? verifyEmail(token) : Promise.reject(new Error("This page needs the link from your email."));
    attempt
      .then(() => setState("done"))
      .catch((error) => {
        setState("failed");
        setProblem(messageOf(error));
      });
  }, []);

  if (state === "checking") {
    return (
      <AuthShell eyebrow="Account · Confirm email" title="Confirming…">
        <Notice>One moment.</Notice>
      </AuthShell>
    );
  }
  if (state === "done") {
    return (
      <AuthShell eyebrow="Account · Confirmed" title={<>You&rsquo;re <em className="text-ember">in</em>.</>} intro={<p>Your email is confirmed and you are signed in.</p>}>
        <button type="button" className="btn-ink" onClick={() => router.replace("/app")}>
          Start researching <span aria-hidden>→</span>
        </button>
      </AuthShell>
    );
  }
  return (
    <AuthShell eyebrow="Account · Confirm email" title="This link did not work.">
      <form
        className="space-y-8"
        onSubmit={async (event) => {
          event.preventDefault();
          await resendVerification(email).catch(() => undefined);
          setResent(true);
        }}
      >
        {problem && <Problem>{problem}</Problem>}
        <Field label="Your email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <button type="submit" className="btn-ink">
          Send a new link <span aria-hidden>→</span>
        </button>
        {resent && <Notice>If this email needs one, a new link is on its way. {LOCAL_MAIL}</Notice>}
      </form>
    </AuthShell>
  );
}

/* ---------------------------------------------------------------- forgot and reset password */

export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  return (
    <AuthShell
      eyebrow="Account · Forgot password"
      title={<>A new <em className="text-ember">password</em>.</>}
      intro={<p>Enter your email and we will send a link to choose a new password. It works for one hour.</p>}
    >
      {sent ? (
        <div className="space-y-6">
          <Notice>
            Check your email: if this address has an account, the link is on its way. {LOCAL_MAIL}
          </Notice>
          <Link href="/signin" className="link-line text-sm">
            Back to sign in
          </Link>
        </div>
      ) : (
        <form
          className="space-y-8"
          onSubmit={async (event) => {
            event.preventDefault();
            setBusy(true);
            setProblem(null);
            try {
              await forgotPassword(email);
              setSent(true);
            } catch (error) {
              setProblem(messageOf(error));
            } finally {
              setBusy(false);
            }
          }}
        >
          <Field label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          {problem && <Problem>{problem}</Problem>}
          <button type="submit" className="btn-ink" disabled={busy}>
            {busy ? "Sending…" : "Send the link"} <span aria-hidden>→</span>
          </button>
        </form>
      )}
    </AuthShell>
  );
}

export function ResetPasswordPage() {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  return (
    <AuthShell
      eyebrow="Account · New password"
      title={<>Choose a new <em className="text-ember">password</em>.</>}
      intro={<p>You will be signed out on every other device.</p>}
    >
      <form
        className="space-y-8"
        onSubmit={async (event) => {
          event.preventDefault();
          if (password !== again) {
            setProblem("The two passwords are not the same.");
            return;
          }
          setBusy(true);
          setProblem(null);
          try {
            await resetPassword(tokenFromAddress(), password);
            router.replace("/app");
          } catch (error) {
            setProblem(messageOf(error));
          } finally {
            setBusy(false);
          }
        }}
      >
        <Field
          label="New password"
          type="password"
          autoComplete="new-password"
          required
          minLength={8}
          maxLength={200}
          hint="At least 8 characters. Not a common password, and not your email name."
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <Field label="The same again" type="password" autoComplete="new-password" required value={again} onChange={(e) => setAgain(e.target.value)} />
        {problem && <Problem>{problem}</Problem>}
        {problem?.includes("not valid any more") && (
          <Link href="/forgot-password" className="link-line text-sm">
            Ask for a new link
          </Link>
        )}
        <button type="submit" className="btn-ink" disabled={busy}>
          {busy ? "Saving…" : "Save and sign in"} <span aria-hidden>→</span>
        </button>
      </form>
    </AuthShell>
  );
}
