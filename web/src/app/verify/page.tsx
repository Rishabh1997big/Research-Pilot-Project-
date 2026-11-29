import type { Metadata } from "next";
import { VerifyPage } from "@/components/account/AuthFlows";

export const metadata: Metadata = { title: "ResearchPilot · Confirm your email" };

export default function Page() {
  return <VerifyPage />;
}
