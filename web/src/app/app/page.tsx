import type { Metadata } from "next";
import ResearchApp from "@/components/app/ResearchApp";
import Cursor from "@/components/motion/Cursor";

export const metadata: Metadata = { title: "ResearchPilot · Research" };

export default function AppPage() {
  return (
    <>
      <Cursor />
      <ResearchApp />
    </>
  );
}
