import type { Metadata } from "next";
import { RequireAccount } from "@/components/account/AccountKit";
import ResearchApp from "@/components/app/ResearchApp";
import Cursor from "@/components/motion/Cursor";

export const metadata: Metadata = { title: "ResearchPilot · Research" };

export default function AppPage() {
  return (
    <>
      <Cursor />
      {/* with accounts on, signed-out visitors go to Sign in first; with them off, everyone gets in as before */}
      <RequireAccount>
        <ResearchApp />
      </RequireAccount>
    </>
  );
}
