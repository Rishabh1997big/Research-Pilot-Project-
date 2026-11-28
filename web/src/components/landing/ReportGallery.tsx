"use client";

import Image from "next/image";
import { useEffect, useRef } from "react";
import { REPORTS } from "@/lib/content";
import { getGsap, MOTION_OK } from "@/lib/gsap";

/** Pinned section; vertical scroll moves a horizontal track of the six real reports. Reduced motion: a plain
 * horizontally scrollable row (swipe or shift+wheel), nothing pinned. */
export default function ReportGallery() {
  const root = useRef<HTMLElement>(null);
  const track = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const { gsap } = getGsap();
    const mm = gsap.matchMedia();
    mm.add(MOTION_OK, () => {
      const distance = () => (track.current ? track.current.scrollWidth - window.innerWidth : 0);
      const tween = gsap.to(track.current, {
        x: () => -distance(),
        ease: "none",
        scrollTrigger: {
          trigger: root.current,
          start: "top top",
          end: () => `+=${distance()}`,
          pin: true,
          scrub: 1,
          invalidateOnRefresh: true,
        },
      });
      // inside each panel the photograph drifts against the movement (parallax within the gallery)
      gsap.utils.toArray<HTMLElement>(".gallery-photo").forEach((photo) => {
        gsap.fromTo(
          photo,
          { xPercent: -8 },
          {
            xPercent: 8,
            ease: "none",
            scrollTrigger: { trigger: photo, containerAnimation: tween, start: "left right", end: "right left", scrub: true },
          },
        );
      });
    }, root);
    return () => mm.revert();
  }, []);

  return (
    <section
      id="reports"
      ref={root}
      aria-labelledby="reports-title"
      className="relative overflow-hidden bg-paper motion-reduce:overflow-x-auto"
    >
      <div ref={track} className="flex h-[100svh] min-h-[600px] items-stretch gap-[4vw] px-6 py-24 md:px-12 md:py-28 [width:max-content]">
        <div className="flex w-[78vw] shrink-0 flex-col justify-end md:w-[34vw]">
          <h2 id="reports-title" className="display text-[clamp(2.8rem,6vw,6rem)]">
            Six questions, <em className="text-ember">answered</em> with sources.
          </h2>
          <p className="mt-6 max-w-[34ch] text-slate">
            Real reports from the evaluation set. Every sentence below came with a citation to the page it was read on.
          </p>
        </div>

        {REPORTS.map((r, i) => (
          <article
            key={r.title}
            className={`group flex w-[78vw] shrink-0 flex-col md:w-[38vw] ${i % 2 ? "md:pt-[12vh]" : "md:pb-[12vh]"}`}
            data-cursor
          >
            <div className="relative h-[34vh] overflow-hidden md:h-[40vh]">
              <div className="gallery-photo absolute -inset-x-[10%] inset-y-0">
                <Image
                  src={r.photo}
                  alt=""
                  fill
                  sizes="(min-width: 768px) 46vw, 90vw"
                  className="object-cover transition-transform duration-[1.2s] ease-[cubic-bezier(.16,1,.3,1)] group-hover:scale-[1.06]"
                />
              </div>
              <span className="display absolute left-4 top-3 text-5xl text-paper mix-blend-difference" aria-hidden>
                {String(i + 1).padStart(2, "0")}
              </span>
            </div>
            <div className="mt-6 border-t border-ink/15 pt-5 transition-colors duration-500 group-hover:border-ember">
              <p className="eyebrow text-slate">{r.kind}</p>
              <h3 className="display mt-3 text-[clamp(1.6rem,2.4vw,2.4rem)] leading-[1.02]">{r.title}</h3>
              <blockquote className="mt-4 max-w-[46ch] text-[0.95rem] leading-relaxed text-slate">“{r.excerpt}”</blockquote>
              <p className="mt-4 text-sm tabular-nums">
                {r.words} words <span className="text-slate">/</span> {r.sources} sources
              </p>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
