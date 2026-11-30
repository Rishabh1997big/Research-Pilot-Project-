import type { Metadata } from "next";
import { AccountPage } from "@/components/account/AccountPages";

export const metadata: Metadata = { title: "ResearchPilot · Account" };

export default function Page() {
  return <AccountPage />;
}
