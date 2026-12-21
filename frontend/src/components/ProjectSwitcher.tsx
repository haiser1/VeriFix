"use client";

import {
  Check,
  ChevronDown,
  FlaskConical,
  FolderGit2,
  Loader2,
  LogOut,
  Plus,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { messageFromError } from "@/components/manage/ui";
import { verifixApi } from "@/lib/api";
import type { Project, SessionUser } from "@/lib/types";

interface ProjectSwitcherProps {
  currentProjectId?: string;
  triggerClassName?: string;
}

export function ProjectSwitcher({
  currentProjectId,
  triggerClassName = "",
}: ProjectSwitcherProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [session, setSession] = useState<SessionUser | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    Promise.all([verifixApi.me(), verifixApi.listProjects()])
      .then(([currentSession, projectList]) => {
        if (cancelled) return;
        setSession(currentSession);
        setProjects(projectList);
      })
      .catch((requestError) => {
        if (!cancelled) setError(messageFromError(requestError));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onMouseDown = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setOpen(false);
        setError(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        setError(null);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const close = () => {
    setOpen(false);
    setError(null);
  };

  const activateWorkspace = async (workspaceId: string) => {
    if (!session || workspaceId === session.active_workspace_id) return;
    setBusy("workspace");
    setError(null);
    try {
      await verifixApi.activateWorkspace(workspaceId);
      window.location.assign("/projects");
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const signOut = async () => {
    setBusy("signout");
    setError(null);
    try {
      await verifixApi.logout();
      window.location.assign("/");
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const openDemoWorkspace = async () => {
    setBusy("demo");
    setError(null);
    try {
      const demo = await verifixApi.createDemoWorkspace();
      window.location.assign(demo.redirect_to);
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        aria-haspopup="true"
        aria-expanded={open}
        onClick={() => {
          if (open) {
            close();
          } else {
            setOpen(true);
          }
        }}
        className={`inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-400 transition hover:border-cyan-500/40 hover:text-cyan-200 ${triggerClassName}`}
      >
        <FolderGit2 className="h-3 w-3" />
        Projects
        <ChevronDown
          className={`h-3 w-3 transition ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open ? (
        <div className="absolute right-0 z-50 mt-2 w-80 max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl border border-slate-700 bg-slate-950 shadow-2xl shadow-black/50">
          {loading && !session ? (
            <div className="flex items-center gap-2 px-4 py-4 text-xs text-slate-400">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-300" />
              Loading workspace…
            </div>
          ) : session ? (
            <>
              {error ? (
                <p className="m-2 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                  {error}
                </p>
              ) : null}

              <section className="border-b border-slate-800 p-2">
                <p className="px-2 py-1 text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-500">
                  Workspace
                </p>
                <div className="max-h-40 space-y-0.5 overflow-y-auto">
                  {session.workspaces.length === 0 ? (
                    <p className="px-2 py-2 text-xs text-slate-500">
                      No workspaces yet.
                    </p>
                  ) : (
                    session.workspaces.map((workspace) => {
                      const active = workspace.id === session.active_workspace_id;
                      return (
                        <button
                          key={workspace.id}
                          type="button"
                          disabled={busy !== null}
                          onClick={() => void activateWorkspace(workspace.id)}
                          className={`flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-xs transition disabled:opacity-50 ${
                            active
                              ? "bg-cyan-500/10 text-cyan-100"
                              : "text-slate-300 hover:bg-slate-900 hover:text-slate-100"
                          }`}
                        >
                          <Users className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                          <span className="min-w-0 flex-1 truncate">
                            {workspace.name}
                          </span>
                          {busy === "workspace" ? (
                            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-cyan-300" />
                          ) : active ? (
                            <Check className="h-3.5 w-3.5 shrink-0 text-cyan-300" />
                          ) : null}
                        </button>
                      );
                    })
                  )}
                </div>
              </section>

              <section className="p-2">
                <div className="flex items-center justify-between px-2 py-1">
                  <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-500">
                    Projects
                  </p>
                  <Link
                    href="/projects"
                    onClick={close}
                    className="text-[10px] font-medium text-cyan-300 transition hover:text-cyan-200"
                  >
                    All projects
                  </Link>
                </div>
                <div className="max-h-56 space-y-0.5 overflow-y-auto">
                  {loading && projects.length === 0 ? (
                    <div className="flex items-center gap-2 px-2 py-2 text-xs text-slate-500">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      Loading projects…
                    </div>
                  ) : projects.length === 0 ? (
                    <p className="px-2 py-2 text-xs text-slate-500">
                      No projects in this workspace yet.
                    </p>
                  ) : (
                    projects.map((project) => {
                      const active = project.id === currentProjectId;
                      return (
                        <Link
                          key={project.id}
                          href={`/projects/${project.id}`}
                          onClick={close}
                          className={`flex items-center gap-2 rounded-lg px-2 py-2 text-xs transition ${
                            active
                              ? "bg-cyan-500/10 text-cyan-100"
                              : "text-slate-300 hover:bg-slate-900 hover:text-slate-100"
                          }`}
                        >
                          <FolderGit2 className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                          <span className="min-w-0 flex-1 truncate">
                            {project.name}
                          </span>
                          {active ? (
                            <Check className="h-3.5 w-3.5 shrink-0 text-cyan-300" />
                          ) : null}
                        </Link>
                      );
                    })
                  )}
                </div>
              </section>

              <section className="border-t border-slate-800 p-2">
                {session.active_workspace_id ? (
                  <a
                    href="/manage?tab=projects&new=1"
                    onClick={close}
                    className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-xs font-medium text-slate-300 transition hover:bg-slate-900 hover:text-cyan-200"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    New project
                  </a>
                ) : (
                  <p className="px-2 py-2 text-xs leading-5 text-slate-500">
                    Create a workspace first to add a project.
                  </p>
                )}
                {session.active_workspace?.is_demo !== true ? (
                  <button
                    type="button"
                    onClick={() => void openDemoWorkspace()}
                    disabled={busy !== null}
                    className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-xs text-slate-400 transition hover:bg-slate-900 hover:text-cyan-200 disabled:opacity-50"
                  >
                    {busy === "demo" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <FlaskConical className="h-3.5 w-3.5 text-cyan-300/70" />
                    )}
                    Try Demo Workspace
                  </button>
                ) : null}
              </section>

              <section className="border-t border-slate-800 p-2">
                <button
                  type="button"
                  onClick={() => void signOut()}
                  disabled={busy !== null}
                  className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-xs text-slate-400 transition hover:bg-slate-900 hover:text-slate-200 disabled:opacity-50"
                >
                  {busy === "signout" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <LogOut className="h-3.5 w-3.5" />
                  )}
                  Sign out
                </button>
              </section>
            </>
          ) : (
            <div className="p-4 text-xs leading-5 text-slate-400">
              {error ?? "Unable to load workspace."}
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}
