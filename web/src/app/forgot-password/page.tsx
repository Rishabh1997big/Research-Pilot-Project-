import type { Metadata } from "next";
import { ForgotPasswordPage } from "@/components/account/AuthFlows";

export const metadata: Metadata = { title: "ResearchPilot · Forgot password" };

export default function Page() {
  return <ForgotPasswordPage />;
}
