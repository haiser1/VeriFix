"use client";

import { ShieldCheck } from "lucide-react";
import Link from "next/link";

import { AuthCta } from "./AuthCta";

const LINKS = [
  { href: "#pipeline", label: "Pipeline" },
  { href: "#agents", label: "Agents" },
  { href: "#security", label: "Security" },
  { href: "#integrations", label: "Integrations" },
];

export function Navbar() {
  return (
    <header className="sticky top-0 z-30 border-b border-slate-800/70 bg-[#060a11]/85 backdrop-blur-xl">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
        <Link href="/" className="flex items-center gap-2.5">
          <span className="relative inline-flex h-9 w-9 items-center justify-center rounded-xl border border-cyan-400/30 bg-gradient-to-br from-cyan-400/20 to-emerald-400/5 text-cyan-300">
            <ShieldCheck className="h-4 w-4" />
            <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,0.8)]" />
          </span>
          <span className="text-base font-semibold tracking-tight text-slate-100">
            VeriFix
          </span>
        </Link>

        <nav className="hidden items-center gap-6 md:flex">
          {LINKS.map((link) => (
            <a
              key={link.href}
              href={link.href}
              className="text-sm text-slate-400 transition hover:text-cyan-200"
            >
              {link.label}
            </a>
          ))}
        </nav>

        <AuthCta className="!px-4 !py-2 !text-xs" />
      </div>
    </header>
  );
}
