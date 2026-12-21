"use client";

import { FolderGit2, Settings } from "lucide-react";
import Link from "next/link";

import { ProjectSwitcher } from "@/components/ProjectSwitcher";
import { DemoModeBadge } from "@/components/DemoModeBadge";
import { VeriFixMark } from "@/components/VeriFixMark";
import { useIsDemoWorkspace } from "@/hooks/useIsDemoWorkspace";
import { ProjectManager } from "@/components/manage/ProjectManager";

export default function ProjectsPage() {
  const isDemo = useIsDemoWorkspace();
  return (
    <div className="min-h-screen bg-[#060a11]">
      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-[#060a11]/90 backdrop-blur-xl">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Link
            href="/projects"
            aria-label="VeriFix projects overview"
            className="flex items-center gap-3 transition hover:opacity-90"
          >
            <span className="relative inline-flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-400/30 bg-gradient-to-br from-cyan-400/20 to-emerald-400/5 text-cyan-100">
              <VeriFixMark className="h-7 w-7" />
              <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,0.8)]" />
            </span>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-semibold tracking-tight text-slate-100">
                  VeriFix
                </h1>
                <span className="rounded-full border border-slate-800 bg-slate-900 px-2 py-0.5 text-[10px] uppercase tracking-[0.16em] text-slate-500">
                  Projects
                </span>
              </div>
              <p className="text-xs text-slate-500">
                Overview of services connected to VeriFix.
              </p>
            </div>
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            {isDemo ? <DemoModeBadge /> : null}
            <Link
              href="/manage"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-400 transition hover:border-cyan-500/40 hover:text-cyan-200"
            >
              <Settings className="h-3 w-3" />
              Manage
            </Link>
            <ProjectSwitcher />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1500px] px-4 py-5 sm:px-6">
        <div className="mb-4 flex items-center gap-2 text-xs text-slate-500">
          <FolderGit2 className="h-4 w-4 text-cyan-300" />
          Select a project to open its command center, or create a new one.
        </div>
        <ProjectManager />
      </main>
    </div>
  );
}
