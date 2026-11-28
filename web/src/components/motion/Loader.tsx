"use client";

import { useEffect, useRef, useState } from "react";
import { getGsap, LOADED_EVENT, MOTION_OK } from "@/lib/gsap";

/** Page load: an ink curtain counts to 100, the wordmark settles, then the curtain lifts and the hero plays. */
export default function Loader() {
  const curtain = useRef<HTMLDivElement>(null);
  const count = useRef<HTMLSpanElement>(null);
  const [gone, setGone] = useState(false);

  useEffect(() => {
    const done = () => {
      setGone(true);
      window.dispatchEvent(new Event(LOADED_EVENT));
    };
    if (!window.matchMedia(MOTION_OK).matches) {
      done();
      return;
    }
    const { gsap } = getGsap();
    const counter = { v: 0 };
    const tl = gsap.timeline({ onComplete: done });
    tl.to(counter, {
      v: 100,
      duration: 1.4,
      ease: "power2.inOut",
      onUpdate: () => {
        if (count.current) count.current.textContent = String(Math.round(counter.v)).padStart(3, "0");
      },
    })
      .from(".loader-word span", { yPercent: 110, duration: 0.8, stagger: 0.04, ease: "expo.out" }, 0.15)
      .to(".loader-word span", { yPercent: -110, duration: 0.6, stagger: 0.02, ease: "expo.in" }, "+=0.15")
      .to(curtain.current, { yPercent: -100, duration: 0.9, ease: "expo.inOut" }, "-=0.25");
    return () => {
      tl.kill();
    };
  }, []);

  if (gone) return null;
  return (
    <div
      ref={curtain}
      className="fixed inset-0 z-(--z-curtain) flex flex-col justify-between bg-ink px-6 py-6 text-paper md:px-12 md:py-10"
      aria-hidden
    >
      <span className="eyebrow text-paper/60">A research agent with a reading habit</span>
      <div className="loader-word display overflow-hidden text-[clamp(3rem,12vw,10rem)]">
        {"ResearchPilot".split("").map((c, i) => (
          <span key={i} className="inline-block">
            {c}
          </span>
        ))}
      </div>
      <div className="flex items-end justify-between">
        <span className="eyebrow text-paper/60">Loading the reading room</span>
        <span ref={count} className="display text-[clamp(2rem,6vw,4rem)] tabular-nums text-ember">
          000
        </span>
      </div>
    </div>
  );
}
