"use client";

/** Sign in and sign up: a username and a password, nothing else (docs/ACCOUNTS.md). */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { AuthShell, Field, Problem, messageOf, nextPath } from "@/components/account/AccountKit";
import { signIn, signUp } from "@/lib/api";

const USERNAME_HINT = "3 to 30 letters, digits, dots, dashes or underscores.";
const PASSWORD_HINT = "At least 8 characters. Not a common password, and not your username.";

/* ---------------------------------------------------------------- sign in */

export function SignInPage() {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      await signIn(username, password, remember);
      router.replace(nextPath());
    } catch (error) {
      setProblem(messageOf(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell eyebrow="Account · Sign in" title={<>Welcome <em className="text-ember">back</em>.</>}>
      <form className="space-y-8" onSubmit={submit}>
        <Field label="Username" autoComplete="username" required value={username} onChange={(e) => setUsername(e.target.value)} />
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
        <button type="submit" className="btn-ink" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"} <span aria-hidden>→</span>
        </button>
        <p className="text-sm">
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
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (password !== again) {
      setProblem("The two passwords are not the same.");
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      await signUp(username, password);
      router.replace(nextPath());
    } catch (error) {
      setProblem(messageOf(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell
      eyebrow="Account · Sign up"
      title={<>Your reports, <em className="text-ember">kept</em>.</>}
      intro={<p>An account keeps your reports and chats together, and private to you. Keep your password safe: it cannot be recovered.</p>}
    >
      <form className="space-y-8" onSubmit={submit}>
        <Field
          label="Username"
          autoComplete="username"
          required
          minLength={3}
          maxLength={30}
          hint={USERNAME_HINT}
          value={username}
          onChange={(e) => setUsername(e.target.value)}
        />
        <Field
          label="Password"
          type="password"
          autoComplete="new-password"
          required
          minLength={8}
          maxLength={200}
          hint={PASSWORD_HINT}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <Field label="The same again" type="password" autoComplete="new-password" required value={again} onChange={(e) => setAgain(e.target.value)} />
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
