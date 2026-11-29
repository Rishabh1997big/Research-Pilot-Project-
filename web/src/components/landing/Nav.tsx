import Link from "next/link";
import NavAccount from "@/components/landing/NavAccount";

/** Fixed top bar. mix-blend-difference keeps it readable over paper and ink scenes alike. */
export default function Nav() {
  return (
    <header className="fixed inset-x-0 top-0 z-(--z-nav) text-[#f2ede4] mix-blend-difference">
      <nav className="flex items-center justify-between px-6 py-4 md:px-12" aria-label="Main">
        <Link href="/" className="link-line display text-xl tracking-tight" aria-label="ResearchPilot home">
          ResearchPilot
        </Link>
        <ul className="flex items-center gap-5 text-sm md:gap-9">
          <li className="hidden sm:block">
            <a href="#how" className="link-line">
              How it works
            </a>
          </li>
          <li className="hidden sm:block">
            <a href="#reports" className="link-line">
              Reports
            </a>
          </li>
          <li className="hidden sm:block">
            <NavAccount />
          </li>
          <li>
            <Link href="/app" className="link-line">
              Open the app <span className="arrow" aria-hidden>→</span>
            </Link>
          </li>
        </ul>
      </nav>
    </header>
  );
}
