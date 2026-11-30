"use client";

import Image from "next/image";
import Link from "next/link";
import { useEffect, useRef } from "react";
import SplitText from "@/components/motion/SplitText";
import { PHOTOS } from "@/lib/content";
import { getGsap, LOADED_EVENT, MOTION_OK } from "@/lib/gsap";

/** Full-screen, asymmetric: the headline sits low-left and huge; the photographs stack top-right in parallax. */
export default function Hero() {
  const root = useRef<HTMLElement>(null);

  useEffect(() => {
    const { gsap } = getGsap();
    const mm = gsap.matchMedia();
    mm.add(MOTION_OK, () => {
      // hidden until the curtain lifts (the loader covers the page meanwhile; no JS = everything visible)
      gsap.set(".hero-char", { yPercent: 115 });
      gsap.set(".hero-photo", { clipPath: "inset(100% 0% 0% 0%)" });
      gsap.set(".hero-fade", { autoAlpha: 0, y: 24 });

      const play = () => {
        gsap
          .timeline({ defaults: { ease: "expo.out" } })
          .to(".hero-char", { yPercent: 0, duration: 1.3, stagger: 0.028 })
          .to(".hero-photo", { clipPath: "inset(0% 0% 0% 0%)", duration: 1.4, stagger: 0.12, ease: "expo.inOut" }, 0.1)
          .to(".hero-fade", { autoAlpha: 1, y: 0, duration: 1, stagger: 0.08 }, 0.6);
      };
      window.addEventListener(LOADED_EVENT, play, { once: true });

      // parallax: each layer drifts at its own speed while the hero scrolls away
      gsap.utils.toArray<HTMLElement>("[data-speed]").forEach((layer) => {
        gsap.to(layer, {
          yPercent: Number(layer.dataset.speed),
          ease: "none",
          scrollTrigger: { trigger: root.current, start: "top top", end: "bottom top", scrub: true },
        });
      });
      return () => window.removeEventListener(LOADED_EVENT, play);
    }, root);
    return () => mm.revert();
  }, []);

  return (
    <section ref={root} className="relative h-[100svh] min-h-[640px] overflow-hidden" aria-labelledby="hero-title">
      {/* photographs: top-right, overlapping, each on its own parallax layer */}
      <div className="absolute right-0 top-0 h-[40%] w-[72%] md:h-[66%] md:w-[46%]" data-speed="18">
        <div className="hero-photo relative h-full w-full">
          <Image src={PHOTOS.pages} alt="Open pages scattered across a table" fill priority sizes="(min-width: 768px) 46vw, 64vw" className="object-cover" />
        </div>
      </div>
      <div className="absolute right-[38%] top-[34%] hidden h-[30%] w-[19%] md:block" data-speed="-14">
        <div className="hero-photo relative h-full w-full border-[10px] border-paper">
          <Image src={PHOTOS.coffeeBook} alt="An open book beside a cup of coffee" fill sizes="19vw" className="object-cover" />
        </div>
      </div>
      <div className="absolute hidden md:right-[4%] md:top-[64%] md:block md:h-[22%] md:w-[15%]" data-speed="-32">
        <div className="hero-photo relative h-full w-full">
          <Image src={PHOTOS.pen} alt="A fountain pen writing on paper" fill sizes="(min-width: 768px) 15vw, 26vw" className="object-cover" />
        </div>
      </div>

      <div className="absolute inset-x-0 bottom-0 z-(--z-raised) px-6 pb-8 md:px-12 md:pb-12">
        <h1 id="hero-title" className="display text-[clamp(3.6rem,13.5vw,14rem)]">
          <SplitText text="Ask once." charClass="hero-char" className="block" />
          <SplitText text="Read everything." italic={["everything"]} charClass="hero-char" className="block pl-[6vw] [&_em]:text-ember" />
        </h1>
        <div className="mt-8 flex flex-col gap-6 md:mt-10 md:flex-row md:items-end md:justify-between">
          <p className="hero-fade max-w-[34ch] text-base leading-relaxed text-slate md:ml-[6vw] md:text-lg">
            It plans the research, reads the web, writes a report citing every claim, checks itself, then answers
            your questions.
          </p>
          <Link href="/app" className="hero-fade link-line self-start text-lg md:self-auto">
            Start a report <span className="arrow" aria-hidden>→</span>
          </Link>
        </div>
      </div>
    </section>
  );
}
