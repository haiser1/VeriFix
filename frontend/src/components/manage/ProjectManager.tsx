"use client";

import {
  Activity,
  FolderGit2,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useIsDemoWorkspace } from "@/hooks/useIsDemoWorkspace";
import { useNotificationsEnabled } from "@/hooks/useNotificationsEnabled";
import { DemoModeNotice } from "@/components/DemoModeBadge";
import { verifixApi } from "@/lib/api";
import type {
  GitHubRepository,
  IntegrationRecord,
  LlmIntegration,
  NotificationIntegration,
  ObservabilityIntegration,
  Project,
  ProjectPayload,
  ProjectResolvedStatus,
  SandboxProfile,
  SentryProject,
  VcsIntegration,
} from "@/lib/types";
import {
  Banner,
  Field,
  InfoTip,
  LoadingCard,
  dangerButtonClass,
  inputClass,
  messageFromError,
  primaryButtonClass,
  secondaryButtonClass,
} from "./ui";

type ProjectFormState = {
  name: string;
  repo_url: string;
  default_branch: string;
  service_name: string;
  observability_project_slug: string;
  vcs_integration_id: string;
  observability_integration_id: string;
  llm_integration_id: string;
  notification_integration_id: string;
  sandbox_profile_id: string;
  branch_prefix: string;
  confidence_threshold: string;
  test_command_override: string;
  auto_remediate: boolean;
  is_active: boolean;
};

const EMPTY_FORM: ProjectFormState = {
  name: "",
  repo_url: "",
  default_branch: "main",
  service_name: "",
  observability_project_slug: "",
  vcs_integration_id: "",
  observability_integration_id: "",
  llm_integration_id: "",
  notification_integration_id: "",
  sandbox_profile_id: "",
  branch_prefix: "fix/verifix-",
  confidence_threshold: "0.85",
  test_command_override: "",
  auto_remediate: true,
  is_active: true,
};

function toForm(project: Project): ProjectFormState {
  return {
    name: project.name,
    repo_url: project.repo_url ?? "",
    default_branch: project.default_branch,
    service_name: project.service_name ?? "",
    observability_project_slug: project.observability_project_slug ?? "",
    vcs_integration_id: project.vcs_integration_id ?? "",
    observability_integration_id: project.observability_integration_id ?? "",
    llm_integration_id: project.llm_integration_id ?? "",
    notification_integration_id: project.notification_integration_id ?? "",
    sandbox_profile_id: project.sandbox_profile_id ?? "",
    branch_prefix: project.branch_prefix,
    confidence_threshold: String(project.confidence_threshold),
    test_command_override: project.test_command_override ?? "",
    auto_remediate: project.auto_remediate,
    is_active: project.is_active,
  };
}

function toPayload(form: ProjectFormState): ProjectPayload {
  return {
    name: form.name.trim(),
    repo_url: form.repo_url.trim() || null,
    default_branch: form.default_branch.trim(),
    service_name: form.service_name.trim() || null,
    observability_project_slug:
      form.observability_project_slug.trim() || null,
    vcs_integration_id: form.vcs_integration_id || null,
    observability_integration_id: form.observability_integration_id || null,
    llm_integration_id: form.llm_integration_id || null,
    notification_integration_id: form.notification_integration_id || null,
    sandbox_profile_id: form.sandbox_profile_id || null,
    branch_prefix: form.branch_prefix.trim(),
    confidence_threshold: Number(form.confidence_threshold),
    test_command_override: form.test_command_override.trim() || null,
    auto_remediate: form.auto_remediate,
    is_active: form.is_active,
  };
}

function sourceClasses(source: string): string {
  if (source === "database") {
    return "border-cyan-400/30 bg-cyan-400/10 text-cyan-300";
  }
  if (source === "env") {
    return "border-amber-400/30 bg-amber-400/10 text-amber-300";
  }
  return "border-slate-600/30 bg-slate-600/10 text-slate-400";
}

export function ProjectManager() {
  const [projects, setProjects] = useState<Project[]>([]);
  const isDemo = useIsDemoWorkspace();
  const notificationsEnabled = useNotificationsEnabled();
  const [vcs, setVcs] = useState<VcsIntegration[]>([]);
  const [observability, setObservability] = useState<ObservabilityIntegration[]>([]);
  const [llm, setLlm] = useState<LlmIntegration[]>([]);
  const [notifications, setNotifications] = useState<NotificationIntegration[]>([]);
  const [sandboxes, setSandboxes] = useState<SandboxProfile[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Project | null>(null);
  const [form, setForm] = useState<ProjectFormState>(EMPTY_FORM);
  const [resolvedId, setResolvedId] = useState<string | null>(null);
  const [resolved, setResolved] = useState<ProjectResolvedStatus | null>(null);
  const [githubRepos, setGithubRepos] = useState<GitHubRepository[]>([]);
  const [sentryProjects, setSentryProjects] = useState<SentryProject[]>([]);

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const [projectList, vcsList, obsList, llmList, notifList, sandboxList] =
        await Promise.all([
          verifixApi.listProjects(),
          verifixApi.listIntegrations("vcs"),
          verifixApi.listIntegrations("observability"),
          verifixApi.listIntegrations("llm"),
          notificationsEnabled
            ? verifixApi.listIntegrations("notifications")
            : Promise.resolve([] as IntegrationRecord[]),
          verifixApi.listSandboxProfiles(),
        ]);
      setProjects(projectList);
      setVcs(vcsList as VcsIntegration[]);
      setObservability(obsList as ObservabilityIntegration[]);
      setLlm(llmList as LlmIntegration[]);
      setNotifications(notifList as NotificationIntegration[]);
      setSandboxes(sandboxList);
      if (!silent) setError(null);
    } catch (requestError) {
      if (!silent) setError(messageFromError(requestError));
    } finally {
      if (!silent) setLoading(false);
    }
  }, [notificationsEnabled]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (url.searchParams.get("new") !== "1") return;
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError(null);
    url.searchParams.delete("new");
    const query = url.searchParams.toString();
    window.history.replaceState(
      null,
      "",
      `${url.pathname}${query ? `?${query}` : ""}`,
    );
  }, []);

  useEffect(() => {
    if (!formOpen) {
      setGithubRepos([]);
      setSentryProjects([]);
      return;
    }
    let cancelled = false;
    const vcsId = form.vcs_integration_id;
    const obsId = form.observability_integration_id;
    if (!vcsId && !obsId) {
      setGithubRepos([]);
      setSentryProjects([]);
      return;
    }
    if (vcsId) {
      verifixApi
        .githubRepositories(vcsId)
        .then((repos) => {
          if (!cancelled) setGithubRepos(repos);
        })
        .catch(() => {
          if (!cancelled) setGithubRepos([]);
        });
    }
    if (obsId) {
      verifixApi
        .sentryProjects(obsId)
        .then((items) => {
          if (!cancelled) setSentryProjects(items);
        })
        .catch(() => {
          if (!cancelled) setSentryProjects([]);
        });
    }
    return () => {
      cancelled = true;
    };
  }, [formOpen, form.vcs_integration_id, form.observability_integration_id]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError(null);
  };

  const openEdit = (project: Project) => {
    setEditing(project);
    setForm(toForm(project));
    setFormOpen(true);
    setError(null);
  };

  const closeForm = () => {
    setFormOpen(false);
    setEditing(null);
    setForm(EMPTY_FORM);
  };

  const update = (field: keyof ProjectFormState, value: string | boolean) => {
    setForm((current) => ({ ...current, [field]: value }));
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy("save");
    setError(null);
    setNotice(null);
    try {
      if (editing) {
        await verifixApi.updateProject(editing.id, toPayload(form));
        setNotice("Project updated");
      } else {
        await verifixApi.createProject(toPayload(form));
        setNotice("Project created");
      }
      closeForm();
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (project: Project) => {
    if (!window.confirm(`Delete project "${project.name}"?`)) return;
    setBusy(`delete:${project.id}`);
    setError(null);
    setNotice(null);
    try {
      await verifixApi.deleteProject(project.id);
      if (resolvedId === project.id) {
        setResolvedId(null);
        setResolved(null);
      }
      setNotice("Project deleted");
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const resolve = async (project: Project) => {
    if (resolvedId === project.id) {
      setResolvedId(null);
      setResolved(null);
      return;
    }
    setBusy(`resolve:${project.id}`);
    setError(null);
    try {
      const status = await verifixApi.getProjectResolvedStatus(project.id);
      setResolved(status);
      setResolvedId(project.id);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const nameFor = (list: Array<{ id: string; name: string }>, id: string | null) =>
    id ? (list.find((item) => item.id === id)?.name ?? "missing") : null;

  const connect = async (kind: "github" | "sentry") => {
    setBusy(`connect:${kind}`);
    setError(null);
    try {
      const { install_url } =
        kind === "github"
          ? await verifixApi.githubInstallUrl("/manage?tab=projects")
          : await verifixApi.sentryInstallUrl("/manage?tab=projects");
      window.location.assign(install_url);
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  const selectIntegration = (
    field: "vcs_integration_id" | "observability_integration_id" | "llm_integration_id",
    value: string,
  ) => {
    if (value === "__connect_github__") return void connect("github");
    if (value === "__connect_sentry__") return void connect("sentry");
    if (value === "__new_llm__") {
      window.open("/manage?tab=integrations", "_blank", "noopener");
      return;
    }
    update(field, value);
  };

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-4 py-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-200">Projects</h2>
          <p className="mt-0.5 text-[11px] text-slate-500">
            Link a repository to its integrations and sandbox profile.
          </p>
        </div>
        <button
          type="button"
          onClick={openCreate}
          disabled={isDemo}
          className={`${primaryButtonClass} disabled:opacity-50`}
        >
          <Plus className="h-3.5 w-3.5" />
          New project
        </button>
      </div>

      {isDemo ? (
        <div className="border-b border-slate-800/80 px-4 py-3">
          <DemoModeNotice action="create repo-backed projects" />
        </div>
      ) : null}

      <div className="space-y-4 p-4">
        {error ? (
          <Banner tone="error" message={error} onDismiss={() => setError(null)} />
        ) : null}
        {notice ? (
          <Banner tone="success" message={notice} onDismiss={() => setNotice(null)} />
        ) : null}

        {!isDemo && formOpen ? (
          <form
            onSubmit={(event) => void save(event)}
            className="rounded-xl border border-cyan-500/20 bg-cyan-500/[0.03] p-4"
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  {editing ? "Edit project" : "New project"}
                </h3>
                <p className="mt-0.5 text-[11px] text-slate-500">
                  Unlinked integrations fall back to environment settings.
                </p>
              </div>
              <button
                type="button"
                onClick={closeForm}
                className="rounded-lg p-1.5 text-slate-500 transition hover:bg-slate-800 hover:text-slate-300"
                aria-label="Close form"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              <Field label="Name">
                <input
                  value={form.name}
                  onChange={(event) => update("name", event.target.value)}
                  placeholder="orders-api"
                  required
                  className={inputClass}
                />
              </Field>
              <Field label="Repository URL" hint="Optional — link a repository now or later.">
                <input
                  value={form.repo_url}
                  onChange={(event) => update("repo_url", event.target.value)}
                  placeholder="https://github.com/acme/orders-api"
                  spellCheck={false}
                  className={inputClass}
                />
              </Field>
              <Field label="Repositories" hint="From the linked GitHub App install.">
                <select
                  value={
                    githubRepos.find(
                      (item) =>
                        item.html_url === form.repo_url ||
                        item.full_name === form.repo_url,
                    )?.html_url ?? ""
                  }
                  onChange={(event) => {
                    if (event.target.value === "__connect_github__") {
                      void connect("github");
                      return;
                    }
                    const repo = githubRepos.find(
                      (item) => item.html_url === event.target.value,
                    );
                    update("repo_url", repo ? repo.full_name : event.target.value);
                    if (repo) {
                      update("default_branch", repo.default_branch);
                      if (!form.name) {
                        update("name", repo.full_name.split("/").pop() ?? "");
                      }
                    }
                  }}
                  className={inputClass}
                >
                  <option value="">
                    {githubRepos.length > 0
                      ? "Select a repository…"
                      : "No repositories connected yet"}
                  </option>
                  {githubRepos.map((repo) => (
                    <option key={repo.id} value={repo.html_url}>
                      {repo.full_name} ({repo.default_branch})
                    </option>
                  ))}
                  <option value="__connect_github__">
                    + Connect a new GitHub repository…
                  </option>
                </select>
              </Field>
              <Field label="Default branch">
                <input
                  value={form.default_branch}
                  onChange={(event) => update("default_branch", event.target.value)}
                  required
                  className={inputClass}
                />
              </Field>
              <Field label="Service name" hint="Used to match incoming incidents.">
                <input
                  value={form.service_name}
                  onChange={(event) => update("service_name", event.target.value)}
                  placeholder="orders-api"
                  className={inputClass}
                />
              </Field>
              {form.observability_integration_id ? (
                <Field label="Sentry project" hint="From the linked Sentry install.">
                  <select
                    value={form.observability_project_slug}
                    onChange={(event) =>
                      update("observability_project_slug", event.target.value)
                    }
                    className={inputClass}
                  >
                    <option value="">Select a Sentry project…</option>
                    {form.observability_project_slug &&
                    !sentryProjects.some(
                      (project) => project.slug === form.observability_project_slug,
                    ) ? (
                      <option value={form.observability_project_slug}>
                        {form.observability_project_slug} (not in this organization)
                      </option>
                    ) : null}
                    {sentryProjects.map((project) => (
                      <option key={project.id} value={project.slug}>
                        {project.name} ({project.slug})
                      </option>
                    ))}
                  </select>
                </Field>
              ) : (
                <Field
                  label="Observability project slug"
                  hint="Sentry project slug, not the organization slug."
                >
                  <input
                    value={form.observability_project_slug}
                    onChange={(event) =>
                      update("observability_project_slug", event.target.value)
                    }
                    placeholder="orders-api"
                    className={inputClass}
                  />
                </Field>
              )}
              <Field label="Branch prefix">
                <input
                  value={form.branch_prefix}
                  onChange={(event) => update("branch_prefix", event.target.value)}
                  required
                  className={inputClass}
                />
              </Field>

              <Field label="VCS integration">
                <select
                  value={form.vcs_integration_id}
                  onChange={(event) => selectIntegration("vcs_integration_id", event.target.value)}
                  className={inputClass}
                >
                  <option value="">Use environment fallback</option>
                  {vcs.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name} ({item.provider})
                    </option>
                  ))}
                  <option value="__connect_github__">+ Connect a new GitHub integration…</option>
                </select>
              </Field>
              <Field label="Observability integration">
                <select
                  value={form.observability_integration_id}
                  onChange={(event) =>
                    selectIntegration("observability_integration_id", event.target.value)
                  }
                  className={inputClass}
                >
                  <option value="">Use environment fallback</option>
                  {observability.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name} ({item.provider})
                    </option>
                  ))}
                  <option value="__connect_sentry__">+ Connect a new Sentry integration…</option>
                </select>
              </Field>
              <Field label="LLM integration">
                <select
                  value={form.llm_integration_id}
                  onChange={(event) => selectIntegration("llm_integration_id", event.target.value)}
                  className={inputClass}
                >
                  <option value="">Use environment fallback</option>
                  {llm.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name} ({item.provider})
                    </option>
                  ))}
                  <option value="__new_llm__">+ Add a new LLM integration…</option>
                </select>
              </Field>
              {notificationsEnabled ? (
                <Field label="Notification integration">
                  <select
                    value={form.notification_integration_id}
                    onChange={(event) =>
                      update("notification_integration_id", event.target.value)
                    }
                    className={inputClass}
                  >
                    <option value="">Use environment fallback</option>
                    {notifications.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name} ({item.provider})
                      </option>
                    ))}
                  </select>
                </Field>
              ) : null}
              <Field label="Sandbox profile">
                <select
                  value={form.sandbox_profile_id}
                  onChange={(event) => update("sandbox_profile_id", event.target.value)}
                  className={inputClass}
                >
                  <option value="">Auto-detect from repository</option>
                  {sandboxes.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name} ({item.ecosystem})
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Confidence threshold" hint="0.00 to 1.00.">
                <input
                  type="number"
                  min={0}
                  max={1}
                  step={0.01}
                  value={form.confidence_threshold}
                  onChange={(event) =>
                    update("confidence_threshold", event.target.value)
                  }
                  required
                  className={inputClass}
                />
              </Field>
              <Field
                label="Test command override"
                hint="Leave blank to use the sandbox default."
                className="sm:col-span-2"
              >
                <input
                  value={form.test_command_override}
                  onChange={(event) =>
                    update("test_command_override", event.target.value)
                  }
                  placeholder="python -m pytest -q"
                  className={inputClass}
                />
              </Field>
              <label className="flex items-center gap-2 self-end rounded-xl border border-slate-800 bg-slate-900/60 px-3 py-2.5 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={form.auto_remediate}
                  onChange={(event) => update("auto_remediate", event.target.checked)}
                  className="h-4 w-4 accent-cyan-400"
                />
                Auto-remediate new incidents
                <InfoTip text="When on, incidents this project accepts are sent straight into the remediation pipeline without waiting for a manual start. The human approval gate before opening a PR still applies." />
              </label>
              <label className="flex items-center gap-2 self-end rounded-xl border border-slate-800 bg-slate-900/60 px-3 py-2.5 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={form.is_active}
                  onChange={(event) => update("is_active", event.target.checked)}
                  className="h-4 w-4 accent-cyan-400"
                />
                Active for routing and webhooks
                <InfoTip text="Only active projects are matched when an incoming webhook or demo incident is routed to a service. Turn off to pause a project without deleting its configuration." />
              </label>
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button
                type="submit"
                disabled={busy !== null || isDemo}
                className={primaryButtonClass}
              >
                {busy === "save" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                {editing ? "Save changes" : "Create project"}
              </button>
              <button type="button" onClick={closeForm} className={secondaryButtonClass}>
                Cancel
              </button>
            </div>
          </form>
        ) : null}

        {loading ? (
          <LoadingCard label="Loading projects and linked resources…" />
        ) : projects.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center">
            <FolderGit2 className="mx-auto h-6 w-6 text-slate-600" />
            <p className="mt-2 text-sm font-medium text-slate-300">No projects yet</p>
            <p className="mt-1 text-xs text-slate-500">
              Create a project to resolve repository and integration settings per
              service.
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {projects.map((project) => {
              const links = [
                { label: "VCS", name: nameFor(vcs, project.vcs_integration_id) },
                {
                  label: "Obs",
                  name: nameFor(observability, project.observability_integration_id),
                },
                { label: "LLM", name: nameFor(llm, project.llm_integration_id) },
                ...(notificationsEnabled
                  ? [
                      {
                        label: "Notify",
                        name: nameFor(notifications, project.notification_integration_id),
                      },
                    ]
                  : []),
                {
                  label: "Sandbox",
                  name: nameFor(sandboxes, project.sandbox_profile_id),
                },
              ];
              return (
                <article
                  key={project.id}
                  className="rounded-xl border border-slate-800/80 bg-slate-900/40 p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          href={`/projects/${project.id}`}
                          className="text-sm font-semibold text-slate-100 transition hover:text-cyan-200"
                        >
                          {project.name}
                        </Link>
                        <span
                          className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${
                            project.is_active
                              ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
                              : "border-slate-600/40 bg-slate-600/10 text-slate-400"
                          }`}
                        >
                          <span className="h-1.5 w-1.5 rounded-full bg-current" />
                          {project.is_active ? "Active" : "Paused"}
                        </span>
                      </div>
                      <p className="mt-1 truncate font-mono text-[10px] text-slate-500">
                        {project.repo_url ?? "No repository linked"}
                      </p>
                      <p className="mt-1 text-[10px] text-slate-500">
                        {project.service_name || "no service name"} · branch{" "}
                        {project.default_branch} · confidence{" "}
                        {Math.round(project.confidence_threshold * 100)}% · auto{" "}
                        {project.auto_remediate ? "on" : "off"}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <Link
                        href={`/projects/${project.id}`}
                        className={secondaryButtonClass}
                      >
                        <Activity className="h-3.5 w-3.5" />
                        Command center
                      </Link>
                      <button
                        type="button"
                        onClick={() => void resolve(project)}
                        disabled={busy !== null}
                        className={secondaryButtonClass}
                      >
                        {busy === `resolve:${project.id}` ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RefreshCw className="h-3.5 w-3.5" />
                        )}
                        {resolvedId === project.id ? "Hide" : "Resolve"}
                      </button>
                      <button
                        type="button"
                        onClick={() => openEdit(project)}
                        disabled={busy !== null || isDemo}
                        className={secondaryButtonClass}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() => void remove(project)}
                        disabled={busy !== null || isDemo}
                        className={dangerButtonClass}
                      >
                        {busy === `delete:${project.id}` ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Trash2 className="h-3.5 w-3.5" />
                        )}
                        Delete
                      </button>
                    </div>
                  </div>

                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {links.map((link) => (
                      <span
                        key={link.label}
                        className={`rounded-md px-2 py-1 text-[10px] ${
                          link.name
                            ? "bg-slate-800 text-slate-300"
                            : "bg-slate-950 text-slate-600"
                        }`}
                      >
                        <span className="text-slate-500">{link.label}:</span>{" "}
                        {link.name ?? "fallback"}
                      </span>
                    ))}
                  </div>

                  {resolvedId === project.id && resolved ? (
                    <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                      <div className="flex items-center justify-between gap-2">
                        <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-500">
                          Resolved configuration
                        </p>
                        <button
                          type="button"
                          onClick={() => {
                            setResolvedId(null);
                            setResolved(null);
                          }}
                          className="rounded p-1 text-slate-600 transition hover:text-slate-300"
                          aria-label="Close resolution"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                      <div
                        className={`mt-2 grid gap-2 sm:grid-cols-2 ${
                          notificationsEnabled ? "xl:grid-cols-4" : "xl:grid-cols-3"
                        }`}
                      >
                        {[
                          {
                            key: "vcs",
                            provider: resolved.vcs_provider,
                            configured: resolved.vcs_configured,
                          },
                          {
                            key: "observability",
                            provider: resolved.observability_provider,
                            configured: resolved.observability_configured,
                          },
                          {
                            key: "llm",
                            provider: resolved.llm_provider ?? "unset",
                            configured: resolved.llm_configured,
                          },
                          ...(notificationsEnabled
                            ? [
                                {
                                  key: "notification",
                                  provider: resolved.notification_provider,
                                  configured: resolved.notification_configured,
                                },
                              ]
                            : []),
                        ].map((entry) => {
                          const source = resolved.sources[entry.key] ?? "none";
                          return (
                            <div
                              key={entry.key}
                              className="rounded-lg border border-slate-800 bg-slate-900/50 p-2.5"
                            >
                              <p className="text-[10px] uppercase tracking-wider text-slate-500">
                                {entry.key}
                              </p>
                              <p className="mt-0.5 truncate text-xs font-medium text-slate-200">
                                {entry.provider}
                              </p>
                              <div className="mt-1.5 flex items-center gap-1.5">
                                <span
                                  className={`rounded border px-1.5 py-0.5 text-[9px] uppercase tracking-wider ${sourceClasses(source)}`}
                                >
                                  {source}
                                </span>
                                <span
                                  className={`text-[10px] ${
                                    entry.configured
                                      ? "text-emerald-300"
                                      : "text-rose-300"
                                  }`}
                                >
                                  {entry.configured ? "configured" : "missing"}
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                      <p className="mt-2 text-[10px] text-slate-500">
                        Branch {resolved.default_branch} · prefix{" "}
                        {resolved.branch_prefix} · confidence{" "}
                        {Math.round(resolved.confidence_threshold * 100)}%
                      </p>
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
