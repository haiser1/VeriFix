"use client";

import { FolderGit2 } from "lucide-react";
import Link from "next/link";

import { ProjectSwitcher } from "@/components/ProjectSwitcher";
import { GITHUB_LOGIN_URL, useAuthState } from "./auth";
import { GithubMark } from "./GithubMark";

interface AuthCtaProps {
  className?: string;
  variant?: "primary" | "secondary";
}

const BASE =
  "inline-flex items-center justify-center gap-2 rounded-xl px-5 py-3 text-sm font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300/70 focus-visible:ring-offset-2 focus-visible:ring-offset-[#050912]";

const VARIANTS = {
  primary:
    "bg-cyan-300 text-slate-950 shadow-[0_0_32px_-10px_rgba(34,211,238,0.55)] hover:bg-cyan-200",
  secondary:
    "border border-white/10 bg-white/[0.04] text-slate-100 hover:border-cyan-300/40 hover:bg-white/[0.07]",
};

export function AuthCta({ className = "", variant = "primary" }: AuthCtaProps) {
  const auth = useAuthState();
  const styles = `${BASE} ${VARIANTS[variant]} ${className}`.trim();

  if (auth === "checking") {
    // Default to the sign-in CTA while the session is unknown; it swaps to the
    // dashboard as soon as a 200 response arrives.
    return (
      <a href={GITHUB_LOGIN_URL} className={styles}>
        <GithubMark className="h-4 w-4" />
        Sign in with GitHub
      </a>
    );
  }

  if (auth === "signed-in") {
    const triggerClassName =
      variant === "primary"
        ? "!rounded-xl !border-cyan-300/40 !bg-cyan-300 !px-5 !py-3 !text-sm !font-semibold !text-slate-950 hover:!border-cyan-200 hover:!bg-cyan-200 hover:!text-slate-950"
        : className;
    return <ProjectSwitcher triggerClassName={triggerClassName} />;
  }

  if (auth === "needs-workspace") {
    return (
      <Link href="/onboarding" className={styles}>
        <FolderGit2 className="h-4 w-4" />
        Continue setup
      </Link>
    );
  }

  return (
    <a href={GITHUB_LOGIN_URL} className={styles}>
      <GithubMark className="h-4 w-4" />
      Sign in with GitHub
    </a>
  );
}
