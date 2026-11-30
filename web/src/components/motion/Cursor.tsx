"use client";

import { useEffect, useRef } from "react";
import { getGsap, MOTION_OK } from "@/lib/gsap";

const HOVERABLE = "a, button, input, textarea, select, label, [data-cursor]";

/** A dot that follows the pointer exactly and a ring that trails it; the ring grows over anything clickable.
 * Only with a fine pointer (mouse, trackpad) and motion allowed: touch and reduced-motion keep the native cursor. */
export default function Cursor() {
  const dot = useRef<HTMLDivElement>(null);
  const ring = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!window.matchMedia(`(pointer: fine) and ${MOTION_OK}`).matches) return;
    const { gsap } = getGsap();
    const root = document.documentElement;
    root.classList.add("has-cursor");
    const dotX = gsap.quickTo(dot.current, "x", { duration: 0.08, ease: "power3" });
    const dotY = gsap.quickTo(dot.current, "y", { duration: 0.08, ease: "power3" });
    const ringX = gsap.quickTo(ring.current, "x", { duration: 0.45, ease: "power3" });
    const ringY = gsap.quickTo(ring.current, "y", { duration: 0.45, ease: "power3" });
    gsap.set([dot.current, ring.current], { opacity: 0 });

    const move = (e: PointerEvent) => {
      gsap.to([dot.current, ring.current], { opacity: 1, duration: 0.3, overwrite: "auto" });
      dotX(e.clientX);
      dotY(e.clientY);
      ringX(e.clientX);
      ringY(e.clientY);
    };
    const over = (e: PointerEvent) => {
      ring.current?.classList.toggle("is-hover", Boolean((e.target as HTMLElement).closest(HOVERABLE)));
    };
    const leave = () => gsap.to([dot.current, ring.current], { opacity: 0, duration: 0.3 });

    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("pointerover", over, { passive: true });
    document.addEventListener("pointerleave", leave);
    return () => {
      root.classList.remove("has-cursor");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerover", over);
      document.removeEventListener("pointerleave", leave);
    };
  }, []);

  return (
    <>
      <div ref={ring} className="cursor-ring hidden [html.has-cursor_&]:block" aria-hidden />
      <div ref={dot} className="cursor-dot hidden [html.has-cursor_&]:block" aria-hidden />
    </>
  );
}
