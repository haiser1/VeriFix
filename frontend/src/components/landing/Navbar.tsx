import Link from "next/link";

import { VeriFixMark } from "@/components/VeriFixMark";
import { AuthCta } from "./AuthCta";
import { GithubMark } from "./GithubMark";

const GITHUB_REPO_URL = "https://github.com/haiser1/VeriFix";

const LINKS = [
  { href: "#problem", label: "Problem" },
  { href: "#how-it-works", label: "How it works" },
  { href: "#security", label: "Sandbox" },
  { href: "#integrations", label: "Architecture" },
  { href: "#scope", label: "Scope" },
];

export function Navbar() {
  return (
    <header className="sticky top-0 z-40 border-b border-white/[0.06] bg-[#050912]/80 backdrop-blur-xl">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
        <Link
          href="/"
          aria-label="VeriFix home"
          className="group flex items-center gap-2.5"
        >
          <span className="relative inline-flex h-9 w-9 items-center justify-center rounded-xl border border-cyan-300/25 bg-gradient-to-br from-cyan-300/20 to-emerald-300/[0.04] text-cyan-100 transition group-hover:border-cyan-300/40">
            <VeriFixMark className="h-6 w-6" />
            <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,0.8)]" />
          </span>
          <span className="flex flex-col leading-none">
            <span className="text-base font-semibold tracking-tight text-slate-50">
              VeriFix
            </span>
            <span className="mt-1 hidden text-[10px] uppercase tracking-[0.18em] text-slate-500 sm:block">
              verified incident fixes
            </span>
          </span>
        </Link>

        <nav className="hidden items-center gap-6 md:flex" aria-label="Primary">
          {LINKS.map((link) => (
            <a
              key={link.href}
              href={link.href}
              className="text-sm text-slate-400 transition hover:text-cyan-100"
            >
              {link.label}
            </a>
          ))}
        </nav>

        <div className="flex items-center gap-4">
          <a
            href={GITHUB_REPO_URL}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 transition hover:text-cyan-100"
          >
            <GithubMark className="h-4 w-4" />
            <span className="hidden sm:inline">Open source</span>
          </a>
          <AuthCta
            variant="secondary"
            className="!px-4 !py-2 !text-xs"
          />
        </div>
      </div>
    </header>
  );
}
