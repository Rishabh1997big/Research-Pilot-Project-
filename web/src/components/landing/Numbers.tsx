"use client";

import Image from "next/image";
import { useEffect, useRef } from "react";
import { NUMBERS, PHOTOS } from "@/lib/content";
import { getGsap, MOTION_OK } from "@/lib/gsap";

/** Measured numbers that count up as they enter, set on a staggered (not three-card) grid with a parallax photo. */
export default function Numbers() {
  const root = useRef<HTMLElement>(null);

  useEffect(() => {
    const { gsap } = getGsap();
    const mm = gsap.matchMedia();
    mm.add(MOTION_OK, () => {
      gsap.utils.toArray<HTMLElement>(".count").forEach((el) => {
        const target = Number(el.dataset.value);
        const state = { v: 0 };
        el.textContent = "0";
        gsap.to(state, {
          v: target,
          duration: 1.8,
          ease: "power3.out",
          scrollTrigger: { trigger: el, start: "top 85%", once: true },
          onUpdate: () => {
            el.textContent = String(Math.round(state.v));
          },
        });
      });
      gsap.from(".number-row", {
        y: 80,
        autoAlpha: 0,
        duration: 1.2,
        stagger: 0.12,
        ease: "expo.out",
        scrollTrigger: { trigger: root.current, start: "top 70%" },
      });
      gsap.to(".numbers-photo", {
        yPercent: -22,
        ease: "none",
        scrollTrigger: { trigger: root.current, start: "top bottom", end: "bottom top", scrub: true },
      });
    }, root);
    return () => mm.revert();
  }, []);

  return (
    <section ref={root} aria-labelledby="numbers-title" className="relative px-6 py-[clamp(7rem,18vh,14rem)] md:px-12">
      <div className="pointer-events-none absolute left-0 top-[18%] hidden h-[56%] w-[22%] overflow-hidden md:block">
        <div className="numbers-photo relative h-[130%] w-full">
          <Image src={PHOTOS.stack} alt="" fill sizes="22vw" className="object-cover" />
        </div>
      </div>

      <div className="md:ml-[30%]">
        <h2 id="numbers-title" className="display mb-16 text-[clamp(2.2rem,4vw,3.6rem)]">
          Measured, not <em className="text-ember">promised</em>.
        </h2>
        <ul className="space-y-14 md:space-y-20">
          {NUMBERS.map((n, i) => (
            <li
              key={n.label}
              className={`number-row grid items-end gap-4 border-b border-ink/15 pb-8 md:grid-cols-12 ${i % 2 ? "md:ml-[10%]" : ""}`}
            >
              <p className="display text-[clamp(4.5rem,13vw,11rem)] leading-[0.85] md:col-span-6">
                <span className="count tabular-nums" data-value={n.value}>
                  {n.value}
                </span>
                <span className="text-ember">{n.suffix}</span>
              </p>
              <p className="max-w-[30ch] text-slate md:col-span-5 md:col-start-8 md:pb-4">{n.label}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
