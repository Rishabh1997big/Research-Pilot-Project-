import type { Metadata } from "next";
import { SignInPage } from "@/components/account/AuthFlows";

export const metadata: Metadata = { title: "ResearchPilot · Sign in" };

export default function Page() {
  return <SignInPage />;
}
