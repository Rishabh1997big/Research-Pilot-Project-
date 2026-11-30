"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { accountsRequired, currentUser, type User } from "@/lib/api";

/** The landing bar's account link: "Sign in" or your name, only when accounts are switched on (nothing otherwise). */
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

  if (!state?.required) return null;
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
