"use client";

import Image from "next/image";
import { useEffect, useRef, useState } from "react";
import { CHAPTERS } from "@/lib/content";
import { getGsap, MOTION_OK } from "@/lib/gsap";

// The scene moves from afternoon paper to night ink; text flips with it. (Colour changes, never gradients.)
const SCENES = [
  { bg: "#f2ede4", ink: "#14181f" },
  { bg: "#e8e1d4", ink: "#14181f" },
  { bg: "#e8e1d4", ink: "#14181f" },
  { bg: "#d9d1c3", ink: "#14181f" },
  { bg: "#14181f", ink: "#f2ede4" },
  { bg: "#14181f", ink: "#f2ede4" },
];

/** Scroll-world: one research run in six chapters. With motion allowed it is ONE scrubbed master timeline on a long
 * pinned track; without (reduced motion, or before JavaScript runs) the same chapters are plain stacked sections. */
export default function ScrollWorld() {
  const root = useRef<HTMLElement>(null);
  const [world, setWorld] = useState(false);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the pinned world needs the client's motion setting
    setWorld(window.matchMedia(MOTION_OK).matches);
  }, []);

  useEffect(() => {
    if (!world) return;
    const { gsap } = getGsap();
    const ctx = gsap.context(() => {
      const viewport = root.current?.querySelector<HTMLElement>(".world-viewport");
      const path = root.current?.querySelector<SVGPathElement>(".world-thread");
      const length = path?.getTotalLength() ?? 0;
      if (path) gsap.set(path, { strokeDasharray: length, strokeDashoffset: length });

      const master = gsap.timeline({
        defaults: { ease: "none" },
        scrollTrigger: { trigger: ".world-track", start: "top top", end: "bottom bottom", scrub: 1 },
      });
      const slot = 1 / CHAPTERS.length;
      if (path) master.to(path, { strokeDashoffset: 0, duration: 1 }, 0);
      master.to(".world-progress", { scaleY: 1, duration: 1 }, 0);

      CHAPTERS.forEach((_, i) => {
        const at = i * slot;
        if (i > 0) {
          master.to(viewport ?? {}, { "--scene-bg": SCENES[i].bg, "--scene-ink": SCENES[i].ink, duration: slot * 0.25 }, at);
          master.fromTo(`.world-photo-${i}`, { autoAlpha: 0, scale: 1.18 }, { autoAlpha: 1, scale: 1.04, duration: slot * 0.35 }, at);
          master.to(`.world-photo-${i - 1}`, { autoAlpha: 0, duration: slot * 0.3 }, at + slot * 0.05);
          master.fromTo(`.world-num-${i}`, { autoAlpha: 0, yPercent: 30 }, { autoAlpha: 0.1, yPercent: 0, duration: slot * 0.3 }, at);
          master.to(`.world-num-${i - 1}`, { autoAlpha: 0, yPercent: -30, duration: slot * 0.25 }, at);
        }
        master.to(`.world-photo-${i}`, { yPercent: -6, scale: 1, duration: slot }, at); // the camera drifts in
        master.fromTo(
          `.world-chapter-${i}`,
          { autoAlpha: 0, y: 60 },
          { autoAlpha: 1, y: 0, duration: slot * 0.3, ease: "power2.out" },
          at + (i === 0 ? 0 : slot * 0.12),
        );
        if (i < CHAPTERS.length - 1) {
          master.to(`.world-chapter-${i}`, { autoAlpha: 0, y: -60, duration: slot * 0.25, ease: "power2.in" }, at + slot * 0.72);
        }
        master.to(`.world-mark-${i}`, { color: "#e4572e", duration: slot * 0.1 }, at);
        if (i > 0) master.to(`.world-mark-${i - 1}`, { color: "inherit", opacity: 0.45, duration: slot * 0.1 }, at);
      });
    }, root);
    return () => ctx.revert();
  }, [world]);

  if (!world) {
    // reduced motion / before hydration: the same story, readable as plain sections
    return (
      <section id="how" ref={root} aria-labelledby="how-title" className="px-6 py-[clamp(6rem,15vh,12rem)] md:px-12">
        <h2 id="how-title" className="eyebrow mb-16 text-slate">
          How a report is made
        </h2>
        <ol className="space-y-24">
          {CHAPTERS.map((c, i) => (
            <li key={c.n} className={`grid gap-8 md:grid-cols-12 ${i % 2 ? "md:[&>div:first-child]:order-2" : ""}`}>
              <div className="relative aspect-[4/3] md:col-span-5">
                <Image src={c.photo} alt="" fill sizes="(min-width: 768px) 40vw, 100vw" className="object-cover" />
              </div>
              <div className="md:col-span-6 md:col-start-7 md:self-end">
                <p className="display text-6xl text-ember">{c.n}</p>
                <h3 className="display mt-4 text-[clamp(2.4rem,5vw,4.5rem)]">{c.title}</h3>
                <p className="mt-6 max-w-[42ch] text-lg leading-relaxed text-slate">{c.body}</p>
              </div>
            </li>
          ))}
        </ol>
      </section>
    );
  }

  return (
    <section id="how" ref={root} aria-labelledby="how-title" className="relative">
      <div className="world-track relative h-[360vh] md:h-[520vh]">
        <div
          className="world-viewport sticky top-0 h-[100svh] overflow-hidden"
          style={{ background: "var(--scene-bg)", color: "var(--scene-ink)" }}
        >
          {/* the photographs: one per chapter, cross-fading as the scene changes */}
          <div className="absolute right-0 top-0 h-[46%] w-full md:h-full md:w-[48%]">
            {CHAPTERS.map((c, i) => (
              <div key={c.n} className={`world-photo-${i} absolute inset-0 overflow-hidden`} style={{ opacity: i === 0 ? 1 : 0 }}>
                <Image src={c.photo} alt="" fill sizes="(min-width: 768px) 48vw, 100vw" className="object-cover" priority={i === 0} />
              </div>
            ))}
          </div>

          {/* a giant chapter number behind the words */}
          {CHAPTERS.map((c, i) => (
            <span
              key={c.n}
              className={`world-num-${i} display pointer-events-none absolute -left-[2vw] top-[8%] text-[38vw] md:top-[-6%] md:text-[30vw]`}
              style={{ opacity: i === 0 ? 0.1 : 0 }}
              aria-hidden
            >
              {c.n}
            </span>
          ))}

          {/* the ember thread that ties the chapters together */}
          <svg className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden>
            <path
              className="world-thread"
              d="M 40 980 C 180 760, 90 600, 300 520 S 520 300, 470 180 S 640 40, 980 60"
              fill="none"
              stroke="#e4572e"
              strokeWidth="1.5"
              vectorEffect="non-scaling-stroke"
            />
          </svg>

          {/* chapter marks and the journey's progress */}
          <div className="absolute left-6 top-1/2 hidden -translate-y-1/2 md:left-12 md:flex md:gap-4">
            <div className="relative w-px bg-current/20">
              <div className="world-progress absolute inset-x-0 top-0 h-full origin-top scale-y-0 bg-ember" />
            </div>
            <ol className="eyebrow space-y-4">
              {CHAPTERS.map((c, i) => (
                <li key={c.n} className={`world-mark-${i} ${i === 0 ? "text-ember" : "opacity-60"}`}>
                  {c.n}
                </li>
              ))}
            </ol>
          </div>

          <h2 id="how-title" className="sr-only">
            How a report is made
          </h2>
          <div className="absolute inset-x-6 bottom-[8%] md:bottom-[14%] md:left-[14%] md:right-auto md:w-[40%]">
            {CHAPTERS.map((c, i) => (
              <article key={c.n} className={`world-chapter-${i} absolute bottom-0 left-0 right-0`} style={{ opacity: i === 0 ? 1 : 0 }}>
                <p className="eyebrow mb-5 opacity-70">Chapter {c.n}</p>
                <h3 className="display text-[clamp(2.6rem,6.2vw,6.5rem)]">{c.title}</h3>
                <p className="mt-6 max-w-[40ch] text-base leading-relaxed opacity-75 md:text-lg">{c.body}</p>
              </article>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}
