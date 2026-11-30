import type { Metadata } from "next";
import { LibraryPage } from "@/components/account/AccountPages";

export const metadata: Metadata = { title: "ResearchPilot · My reports & chats" };

export default function Page() {
  return <LibraryPage />;
}
