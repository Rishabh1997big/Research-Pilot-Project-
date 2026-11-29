import type { Metadata } from "next";
import { SignUpPage } from "@/components/account/AuthFlows";

export const metadata: Metadata = { title: "ResearchPilot · Sign up" };

export default function Page() {
  return <SignUpPage />;
}
