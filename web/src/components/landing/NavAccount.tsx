"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { accountsRequired, currentUser, type User } from "@/lib/api";

/** The landing bar's account link: "My reports" or "Sign in" when accounts are switched on; "History" (every report
 * and its chats) when they are off. */
export default function NavAccount() {
  const [state, setState] = useState<{ required: boolean; user: User | null } | null>(null);

  useEffect(() => {
    let alive = true;
    (async () => {
      const required = await accountsRequired();
      const user = required ? await currentUser().catch(() => null) : null;
      if (alive) setState({ required, user });
    })();
    return () => {
      alive = false;
    };
  }, []);

  if (!state) return null;
  if (!state.required) {
    return (
      <Link href="/library" className="link-line">
        History
      </Link>
    );
  }
  return state.user ? (
    <Link href="/library" className="link-line">
      My reports
    </Link>
  ) : (
    <Link href="/signin" className="link-line">
      Sign in
    </Link>
  );
}
