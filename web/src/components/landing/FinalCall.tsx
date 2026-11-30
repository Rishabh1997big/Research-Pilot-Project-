"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import SplitText from "@/components/motion/SplitText";
import { getGsap, MOTION_OK } from "@/lib/gsap";

/** The one call to action that matters: type a topic, start a real run in the app. */
export default function FinalCall() {
  const root = useRef<HTMLElement>(null);
  const router = useRouter();
  const [topic, setTopic] = useState("");

  useEffect(() => {
    const { gsap } = getGsap();
    const mm = gsap.matchMedia();
    mm.add(MOTION_OK, () => {
      gsap.from(".final-char", {
        yPercent: 115,
        duration: 1.2,
        ease: "expo.out",
        stagger: 0.02,
        scrollTrigger: { trigger: root.current, start: "top 70%" },
      });
    }, root);
    return () => mm.revert();
  }, []);

  const start = (event: React.FormEvent) => {
    event.preventDefault();
    const clean = topic.trim();
    router.push(clean ? `/app?topic=${encodeURIComponent(clean)}` : "/app");
  };

  return (
    <section ref={root} aria-labelledby="final-title" className="px-6 pb-16 pt-[clamp(7rem,18vh,14rem)] md:px-12">
      <h2 id="final-title" className="display text-[clamp(3.4rem,11vw,11rem)]">
        <SplitText text="What should" charClass="final-char" className="block" />
        <SplitText text="we research?" italic={["research"]} charClass="final-char" className="block md:pl-[18vw] [&_em]:text-ember" />
      </h2>
      <form onSubmit={start} className="mt-16 flex flex-col gap-6 md:ml-[18vw] md:flex-row md:items-end">
        <label className="flex-1">
          <span className="eyebrow text-slate">Your topic</span>
          <input
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            placeholder="Global art market size in 2025"
            maxLength={300}
            className="mt-3 block w-full border-0 border-b border-ink/30 bg-transparent pb-3 text-[clamp(1.3rem,2.4vw,2rem)] transition-colors placeholder:text-slate hover:border-ink focus:border-ember"
          />
        </label>
        <button type="submit" className="btn-ink">
          Start the research <span aria-hidden>→</span>
        </button>
      </form>

      <footer className="mt-[clamp(6rem,16vh,12rem)] flex flex-col gap-4 border-t border-ink/15 pt-6 text-sm text-slate md:flex-row md:justify-between">
        <p className="display text-lg text-ink">ResearchPilot</p>
        <p>A research agent and a report chat, working from the same sources.</p>
        <a href="#how" className="link-line self-start text-ink">
          Back to how it works <span className="arrow" aria-hidden>↑</span>
        </a>
      </footer>
    </section>
  );
}
