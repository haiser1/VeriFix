"use client";

import {
  Box,
  FolderGit2,
  GitBranch,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { ProjectSwitcher } from "@/components/ProjectSwitcher";
import { VeriFixMark } from "@/components/VeriFixMark";
import { DemoModeBadge } from "@/components/DemoModeBadge";
import { useIsDemoWorkspace } from "@/hooks/useIsDemoWorkspace";
import { IntegrationManager } from "@/components/manage/IntegrationManager";
import { ProjectManager } from "@/components/manage/ProjectManager";
import { SandboxManager } from "@/components/manage/SandboxManager";

type TabId = "projects" | "integrations" | "sandboxes";

const TABS: Array<{
  id: TabId;
  label: string;
  detail: string;
  Icon: typeof GitBranch;
}> = [
  { id: "projects", label: "Projects", detail: "Repo & routing", Icon: FolderGit2 },
  { id: "integrations", label: "Integrations", detail: "VCS, observability, LLM", Icon: GitBranch },
  { id: "sandboxes", label: "Sandboxes", detail: "Images & test runtime", Icon: Box },
];

function isTab(value: string | null): value is TabId {
  return value === "projects" || value === "integrations" || value === "sandboxes";
}

export default function ManagePage() {
  const [tab, setTab] = useState<TabId>("projects");
  const isDemo = useIsDemoWorkspace();

  useEffect(() => {
    const requested = new URL(window.location.href).searchParams.get("tab");
    if (isTab(requested)) {
      setTab(requested);
    }
  }, []);

  const selectTab = (next: TabId) => {
    setTab(next);
    const url = new URL(window.location.href);
    url.searchParams.set("tab", next);
    window.history.replaceState(null, "", url);
  };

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
                  Control plane
                </span>
              </div>
              <p className="text-xs text-slate-500">
                Projects, integration spokes, and sandbox images.
              </p>
            </div>
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            {isDemo ? <DemoModeBadge /> : null}
            <ProjectSwitcher />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1500px] px-4 py-5 sm:px-6">
        <div className="mb-4 grid gap-2 sm:grid-cols-3">
          {TABS.map(({ id, label, detail, Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => selectTab(id)}
              aria-pressed={tab === id}
              className={`flex items-center gap-3 rounded-xl border px-4 py-3 text-left transition ${
                tab === id
                  ? "border-cyan-500/40 bg-cyan-500/[0.07] text-slate-100"
                  : "border-slate-800/80 bg-slate-950/60 text-slate-500 hover:border-slate-700 hover:text-slate-300"
              }`}
            >
              <Icon
                className={`h-4 w-4 shrink-0 ${tab === id ? "text-cyan-300" : "text-slate-600"}`}
              />
              <span className="min-w-0">
                <span className="block text-sm font-medium">{label}</span>
                <span className="block truncate text-[10px] text-slate-600">
                  {detail}
                </span>
              </span>
            </button>
          ))}
        </div>

        {tab === "projects" ? <ProjectManager /> : null}
        {tab === "integrations" ? <IntegrationManager /> : null}
        {tab === "sandboxes" ? <SandboxManager /> : null}
      </main>
    </div>
  );
}
