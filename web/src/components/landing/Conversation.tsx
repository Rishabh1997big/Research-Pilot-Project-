"use client";

import { useEffect, useRef } from "react";
import { EXCHANGE } from "@/lib/content";
import { getGsap, MOTION_OK } from "@/lib/gsap";

/** A real exchange with the report chat, on ink: the question huge on the left, the cited answer offset right. */
export default function Conversation() {
  const root = useRef<HTMLElement>(null);

  useEffect(() => {
    const { gsap } = getGsap();
    const mm = gsap.matchMedia();
    mm.add(MOTION_OK, () => {
      const tl = gsap.timeline({ scrollTrigger: { trigger: root.current, start: "top 65%" } });
      tl.from(".ask-line", { yPercent: 105, duration: 1.2, ease: "expo.out", stagger: 0.1 }).from(
        ".answer-line",
        { autoAlpha: 0, x: 40, duration: 1, ease: "expo.out", stagger: 0.18 },
        0.4,
      );
      gsap.to(".ask-quote", {
        yPercent: -40,
        ease: "none",
        scrollTrigger: { trigger: root.current, start: "top bottom", end: "bottom top", scrub: true },
      });
    }, root);
    return () => mm.revert();
  }, []);

  return (
    <section
      ref={root}
      aria-labelledby="chat-title"
      className="relative overflow-hidden bg-ink px-6 py-[clamp(7rem,18vh,14rem)] text-paper md:px-12"
    >
      <span className="ask-quote display pointer-events-none absolute -top-[6vw] right-[4vw] text-[34vw] leading-none text-paper/[0.05]" aria-hidden>
        “
      </span>
      <h2 id="chat-title" className="eyebrow mb-14 text-paper/60">
        Then you talk to the report
      </h2>
      <div className="grid gap-16 md:grid-cols-12">
        <p className="display text-[clamp(2.6rem,6vw,6rem)] md:col-span-7">
          {["“give me", "conflicts between", "different reports”"].map((line) => (
            <span key={line} className="block overflow-hidden">
              <span className="ask-line block">{line}</span>
            </span>
          ))}
        </p>
        <div className="space-y-6 md:col-span-4 md:col-start-9 md:pt-[16vh]">
          {EXCHANGE.answer.map((line, i) => (
            <p key={line} className="answer-line border-l border-paper/20 pl-5 leading-relaxed text-paper/80">
              {line} <span className="text-ember">[{i + 1}]</span>
            </p>
          ))}
          <p className="answer-line eyebrow pt-4 text-paper/50">Answers come only from the report, with sources.</p>
        </div>
      </div>
    </section>
  );
}
