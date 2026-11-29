import type { Metadata } from "next";
import { ResetPasswordPage } from "@/components/account/AuthFlows";

export const metadata: Metadata = { title: "ResearchPilot · New password" };

export default function Page() {
  return <ResetPasswordPage />;
}
