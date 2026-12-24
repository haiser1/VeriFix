"use client";

import { Loader2, ShieldCheck, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { WorkspaceSwitcher } from "@/components/WorkspaceSwitcher";
import { VeriFixMark } from "@/components/VeriFixMark";
import { useNotificationsEnabled } from "@/hooks/useNotificationsEnabled";
import {
  Banner,
  Field,
  LoadingCard,
  inputClass,
  messageFromError,
  primaryButtonClass,
  secondaryButtonClass,
} from "@/components/manage/ui";
import { verifixApi } from "@/lib/api";
import {
  DEFAULT_LLM_PROVIDER,
  LLM_PROVIDERS,
  findLlmProvider,
} from "@/lib/llmProviders";
import type {
  GitHubRepository,
  LlmIntegration,
  NotificationIntegration,
  ObservabilityIntegration,
  SentryProject,
  SessionUser,
  VcsIntegration,
} from "@/lib/types";

type RepoOption = GitHubRepository & { vcsIntegrationId: string };

export default function OnboardingPage() {
  const router = useRouter();
  const notificationsEnabled = useNotificationsEnabled();
  const [session, setSession] = useState<SessionUser | null>(null);
  const [loadingSession, setLoadingSession] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [workspaceName, setWorkspaceName] = useState("");
  const [choice, setChoice] = useState<"demo" | "real" | null>(null);

  const [projectName, setProjectName] = useState("");
  const [repoUrl, setRepoUrl] = useState("");
  const [defaultBranch, setDefaultBranch] = useState("main");
  const [vcsIntegrationId, setVcsIntegrationId] = useState("");
  const [repoOptions, setRepoOptions] = useState<RepoOption[]>([]);
  const [resourcesLoading, setResourcesLoading] = useState(false);

  const [observability, setObservability] = useState<ObservabilityIntegration[]>([]);
  const [llm, setLlm] = useState<LlmIntegration[]>([]);
  const [notifications, setNotifications] = useState<NotificationIntegration[]>([]);

  const [observabilityId, setObservabilityId] = useState("");
  const [sentryProjects, setSentryProjects] = useState<SentryProject[]>([]);
  const [sentrySlug, setSentrySlug] = useState("");
  const [sentryLoading, setSentryLoading] = useState(false);

  const [llmId, setLlmId] = useState("");
  const [notificationId, setNotificationId] = useState("");

  const [showLlmForm, setShowLlmForm] = useState(false);
  const [llmName, setLlmName] = useState("");
  const [llmProvider, setLlmProvider] = useState<string>(DEFAULT_LLM_PROVIDER.id);
  const [llmBaseUrl, setLlmBaseUrl] = useState(DEFAULT_LLM_PROVIDER.baseUrl);
  const [llmApiKey, setLlmApiKey] = useState("");
  const [llmFastModel, setLlmFastModel] = useState("");
  const [llmReasoningModel, setLlmReasoningModel] = useState("");

  useEffect(() => {
    let cancelled = false;
    verifixApi
      .me()
      .then((current) => {
        if (!cancelled) setSession(current);
      })
      .catch((requestError) => {
        if (!cancelled) setError(messageFromError(requestError));
      })
      .finally(() => {
        if (!cancelled) setLoadingSession(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const activeWorkspaceId = session?.active_workspace_id ?? null;
  const hasWorkspace = session?.has_workspace === true;
  const hasProjects = session?.has_projects === true;
  const activeIsDemo = session?.active_workspace?.is_demo === true;
  // A demo workspace is read-only, so "Create a real workspace" must still
  // walk through workspace + project setup instead of redirecting away.
  const needsWorkspace = !hasWorkspace || activeIsDemo;

  // A user who already has a real workspace goes straight to their dashboard.
  useEffect(() => {
    if (loadingSession || session === null) return;
    if (hasWorkspace && hasProjects && !activeIsDemo) {
      router.replace("/projects");
    } else if (hasWorkspace && !activeIsDemo) {
      // A workspace without a project continues the existing project flow.
      setChoice("real");
    }
  }, [activeIsDemo, hasProjects, hasWorkspace, loadingSession, router, session]);

  useEffect(() => {
    if (!activeWorkspaceId) return;
    let cancelled = false;
    setResourcesLoading(true);
    Promise.all([
      verifixApi.listIntegrations("vcs"),
      verifixApi.listIntegrations("observability"),
      verifixApi.listIntegrations("llm"),
      notificationsEnabled
        ? verifixApi.listIntegrations("notifications")
        : Promise.resolve([]),
    ])
      .then(async ([vcsList, obsList, llmList, notifList]) => {
        if (cancelled) return;
        const vcsItems = vcsList as VcsIntegration[];
        const obsItems = obsList as ObservabilityIntegration[];
        const llmItems = llmList as LlmIntegration[];
        const notifItems = notifList as NotificationIntegration[];
        setObservability(obsItems);
        setLlm(llmItems);
        setNotifications(notifItems);
        setObservabilityId((current) => current || (obsItems[0]?.id ?? ""));
        setLlmId((current) => current || (llmItems[0]?.id ?? ""));
        setNotificationId((current) => current || (notifItems[0]?.id ?? ""));
        if (llmItems.length === 0) setShowLlmForm(true);
        const query = new URLSearchParams(window.location.search);
        if (query.get("github") === "connected") {
          setNotice(
            "GitHub connected. Pick a repository below or enter its URL to continue.",
          );
        } else if (query.get("sentry") === "connected") {
          setNotice("Sentry connected. Pick a Sentry project below to continue.");
        }
        const repoGroups = await Promise.all(
          vcsItems.map(async (item) => {
            const repos = await verifixApi
              .githubRepositories(item.id)
              .catch(() => [] as GitHubRepository[]);
            return repos.map((repo) => ({
              ...repo,
              vcsIntegrationId: item.id,
            }));
          }),
        );
        if (!cancelled) setRepoOptions(repoGroups.flat());
      })
      .catch((requestError) => {
        if (!cancelled) setError(messageFromError(requestError));
      })
      .finally(() => {
        if (!cancelled) setResourcesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeWorkspaceId, notificationsEnabled]);

  useEffect(() => {
    if (!observabilityId) {
      setSentryProjects([]);
      return;
    }
    let cancelled = false;
    setSentryLoading(true);
    verifixApi
      .sentryProjects(observabilityId)
      .then((items) => {
        if (!cancelled) setSentryProjects(items);
      })
      .catch(() => {
        if (!cancelled) setSentryProjects([]);
      })
      .finally(() => {
        if (!cancelled) setSentryLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [observabilityId]);

  const createWorkspace = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("workspace");
    setError(null);
    setNotice(null);
    try {
      const workspace = await verifixApi.createWorkspace(workspaceName.trim());
      setSession((current) =>
        current
          ? {
              ...current,
              active_workspace_id: workspace.id,
              has_workspace: true,
              has_projects: false,
              active_workspace: workspace,
              workspaces: [...current.workspaces, workspace],
            }
          : current,
      );
      setWorkspaceName("");
      setNotice(`Workspace "${workspace.name}" is ready.`);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const openDemoWorkspace = async () => {
    setBusy("demo");
    setError(null);
    setNotice(null);
    try {
      const demo = await verifixApi.createDemoWorkspace();
      router.push(demo.redirect_to);
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  const connectGithub = async () => {
    setBusy("github");
    setError(null);
    try {
      const { install_url } = await verifixApi.githubInstallUrl(
        "/onboarding?github=connected",
      );
      window.location.assign(install_url);
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  const connectSentry = async () => {
    setBusy("sentry");
    setError(null);
    try {
      const { install_url } = await verifixApi.sentryInstallUrl(
        "/onboarding?sentry=connected",
      );
      window.location.assign(install_url);
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  const selectRepo = (value: string) => {
    if (value === "__connect__") {
      void connectGithub();
      return;
    }
    setRepoUrl(value);
    const repo = repoOptions.find((item) => item.html_url === value);
    if (repo) {
      setDefaultBranch(repo.default_branch);
      setVcsIntegrationId(repo.vcsIntegrationId);
      if (!projectName.trim()) {
        setProjectName(repo.full_name.split("/").pop() ?? "");
      }
    }
  };

  const createLlm = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("llm");
    setError(null);
    setNotice(null);
    try {
      const created = (await verifixApi.createIntegration("llm", {
        name: llmName.trim() || `${llmProvider} onboarding`,
        provider: llmProvider,
        base_url: llmBaseUrl.trim() || null,
        fast_model: llmFastModel.trim(),
        reasoning_model: llmReasoningModel.trim(),
        api_key: llmApiKey.trim(),
      })) as LlmIntegration;
      setLlm((current) => [...current, created]);
      setLlmId(created.id);
      setShowLlmForm(false);
      setLlmName("");
      setLlmProvider(DEFAULT_LLM_PROVIDER.id);
      setLlmBaseUrl(DEFAULT_LLM_PROVIDER.baseUrl);
      setLlmApiKey("");
      setLlmFastModel("");
      setLlmReasoningModel("");
      setNotice("LLM integration added.");
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const selectLlmProvider = (providerId: string) => {
    const provider = findLlmProvider(providerId);
    setLlmProvider(providerId);
    setLlmBaseUrl(provider?.baseUrl ?? "");
    setLlmFastModel((current) =>
      provider?.models.includes(current) ? current : "",
    );
    setLlmReasoningModel((current) =>
      provider?.models.includes(current) ? current : "",
    );
  };

  const createProject = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("project");
    setError(null);
    setNotice(null);
    try {
      await verifixApi.createProject({
        name: projectName.trim(),
        repo_url: repoUrl.trim() || null,
        default_branch: defaultBranch.trim() || "main",
        service_name: projectName.trim() || null,
        observability_project_slug: sentrySlug || null,
        vcs_integration_id: vcsIntegrationId || null,
        observability_integration_id: observabilityId || null,
        llm_integration_id: llmId || null,
        notification_integration_id: notificationId || null,
        sandbox_profile_id: null,
        branch_prefix: "fix/verifix-",
        confidence_threshold: 0.85,
        test_command_override: null,
        auto_remediate: true,
        is_active: true,
      });
      router.push("/projects");
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  const repoSelectValue = repoOptions.some((item) => item.html_url === repoUrl)
    ? repoUrl
    : "";
  const selectedLlmProvider = findLlmProvider(llmProvider);

  return (
    <div className="min-h-screen bg-[#060a11]">
      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-[#060a11]/90 backdrop-blur-xl">
        <div className="mx-auto flex max-w-4xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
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
                  Onboarding
                </span>
              </div>
              <p className="text-xs text-slate-500">
                Set up your workspace and first project.
              </p>
            </div>
          </Link>
          <WorkspaceSwitcher key={activeWorkspaceId ?? "no-workspace"} />
        </div>
      </header>

      <main className="mx-auto max-w-4xl px-4 py-8 sm:px-6">
        <div className="space-y-4">
          {error ? (
            <Banner tone="error" message={error} onDismiss={() => setError(null)} />
          ) : null}
          {notice ? (
            <Banner tone="success" message={notice} onDismiss={() => setNotice(null)} />
          ) : null}

          {loadingSession ? (
            <LoadingCard label="Loading your workspace…" />
          ) : session === null ? (
            <LoadingCard label="Redirecting to sign in…" />
          ) : choice === null && needsWorkspace ? (
            <section className="grid gap-4 sm:grid-cols-2">
              <div className="flex flex-col rounded-2xl border border-cyan-500/30 bg-cyan-500/[0.05] p-6">
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-400/30 bg-cyan-400/10 text-cyan-300">
                  <Sparkles className="h-5 w-5" />
                </span>
                <h2 className="mt-4 text-lg font-semibold text-slate-100">
                  Try Demo Workspace
                </h2>
                <p className="mt-2 flex-1 text-sm leading-6 text-slate-400">
                  An isolated workspace with a seeded incident already at the
                  review gate. Watch the full pipeline, approve or reject the
                  patch, and inspect the local pull request preview. Nothing
                  touches GitHub and no integration keys are needed.
                </p>
                <button
                  type="button"
                  onClick={() => void openDemoWorkspace()}
                  disabled={busy !== null}
                  className={`${primaryButtonClass} mt-5`}
                >
                  {busy === "demo" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Sparkles className="h-3.5 w-3.5" />
                  )}
                  {busy === "demo" ? "Preparing demo…" : "Open Demo Workspace"}
                </button>
              </div>

              <div className="flex flex-col rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6">
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-slate-700 bg-slate-900 text-slate-300">
                  <ShieldCheck className="h-5 w-5" />
                </span>
                <h2 className="mt-4 text-lg font-semibold text-slate-100">
                  Create Real Workspace
                </h2>
                <p className="mt-2 flex-1 text-sm leading-6 text-slate-500">
                  Connect a GitHub repository, a Sentry project, and an LLM
                  provider. VeriFix will open real pull requests for human
                  review and keep your production incident history separate.
                </p>
                <button
                  type="button"
                  onClick={() => setChoice("real")}
                  disabled={busy !== null}
                  className={`${secondaryButtonClass} mt-5`}
                >
                  Create real workspace
                </button>
              </div>
            </section>
          ) : needsWorkspace && choice === "demo" ? (
            <LoadingCard label="Preparing your demo workspace…" />
          ) : needsWorkspace ? (
            <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6 sm:p-8">
              <p className="text-[10px] font-semibold uppercase tracking-[0.2em] text-cyan-300">
                Step 1 of 2
              </p>
              <h2 className="mt-2 text-xl font-semibold text-slate-100">
                Create your workspace
              </h2>
              <p className="mt-2 max-w-xl text-sm leading-6 text-slate-500">
                {session ? `Welcome, ${session.github_username}. ` : ""}
                Workspaces keep your projects, integrations, incidents, and
                sandboxes isolated from other teams.
              </p>
              <form
                onSubmit={(event) => void createWorkspace(event)}
                className="mt-6 max-w-md"
              >
                <Field label="Workspace name">
                  <input
                    value={workspaceName}
                    onChange={(event) => setWorkspaceName(event.target.value)}
                    placeholder={
                      session
                        ? `${session.github_username}-workspace`
                        : "Acme Engineering"
                    }
                    required
                    maxLength={128}
                    className={inputClass}
                  />
                </Field>
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  <button
                    type="submit"
                    disabled={busy !== null || !workspaceName.trim()}
                    className={primaryButtonClass}
                  >
                    {busy === "workspace" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : null}
                    Create workspace
                  </button>
                  <button
                    type="button"
                    onClick={() => setChoice(null)}
                    disabled={busy !== null}
                    className="text-xs text-slate-500 transition hover:text-slate-300"
                  >
                    Back to the demo option
                  </button>
                </div>
              </form>
            </section>
          ) : session ? (
            <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6 sm:p-8">
              <p className="text-[10px] font-semibold uppercase tracking-[0.2em] text-cyan-300">
                Step 2 of 2
              </p>
              <h2 className="mt-2 text-xl font-semibold text-slate-100">
                Create your first project
              </h2>
              <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-500">
                Link a GitHub repository and choose the integrations this project
                uses. Everything except the project name is optional and falls back
                to environment settings when left blank.
              </p>

              <form
                onSubmit={(event) => void createProject(event)}
                className="mt-6 space-y-6"
              >
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="Project name">
                    <input
                      value={projectName}
                      onChange={(event) => setProjectName(event.target.value)}
                      placeholder="orders-api"
                      required
                      maxLength={128}
                      className={inputClass}
                    />
                  </Field>
                  <Field label="Default branch">
                    <input
                      value={defaultBranch}
                      onChange={(event) => setDefaultBranch(event.target.value)}
                      required
                      className={inputClass}
                    />
                  </Field>
                </div>

                <div className="grid gap-4 sm:grid-cols-2">
                  <Field
                    label="GitHub repository"
                    hint="Choose a repository from a connected GitHub App, or connect a new one."
                  >
                    <select
                      value={repoSelectValue}
                      onChange={(event) => selectRepo(event.target.value)}
                      disabled={resourcesLoading || busy === "github"}
                      className={inputClass}
                    >
                      <option value="">
                        {resourcesLoading
                          ? "Loading repositories…"
                          : repoOptions.length > 0
                            ? "Select a repository…"
                            : "No repositories connected yet"}
                      </option>
                      {repoOptions.map((repo) => (
                        <option
                          key={`${repo.vcsIntegrationId}:${repo.id}`}
                          value={repo.html_url}
                        >
                          {repo.full_name} ({repo.default_branch})
                        </option>
                      ))}
                      <option value="__connect__">
                        + Connect a new GitHub repository…
                      </option>
                    </select>
                  </Field>
                  <Field
                    label="Repository URL"
                    hint="Optional. You can also paste a URL manually."
                  >
                    <input
                      value={repoUrl}
                      onChange={(event) => {
                        setRepoUrl(event.target.value);
                        if (!event.target.value.trim()) setVcsIntegrationId("");
                      }}
                      placeholder="https://github.com/acme/orders-api"
                      spellCheck={false}
                      className={inputClass}
                    />
                  </Field>
                </div>

                <div className="grid gap-4 sm:grid-cols-2">
                  <Field
                    label="Sentry project"
                    hint="Pick the Sentry project that reports incidents for this service."
                  >
                    {observability.length === 0 ? (
                      <div className="rounded-xl border border-dashed border-slate-800 px-3 py-2.5 text-xs leading-5 text-slate-500">
                        <p>
                          No observability integration yet. Connect Sentry to
                          pick a project, or leave this as the environment
                          fallback.
                        </p>
                        <button
                          type="button"
                          onClick={() => void connectSentry()}
                          disabled={busy !== null}
                          className={`${secondaryButtonClass} mt-2`}
                        >
                          {busy === "sentry" ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : null}
                          Connect Sentry
                        </button>
                      </div>
                    ) : sentryProjects.length > 0 ? (
                      <select
                        value={sentrySlug}
                        onChange={(event) => setSentrySlug(event.target.value)}
                        className={inputClass}
                      >
                        <option value="">Use environment fallback</option>
                        {sentryProjects.map((project) => (
                          <option key={project.id} value={project.slug}>
                            {project.name} ({project.slug})
                          </option>
                        ))}
                      </select>
                    ) : (
                      <select disabled className={inputClass}>
                        <option value="">
                          {sentryLoading
                            ? "Loading Sentry projects…"
                            : "No Sentry projects found"}
                        </option>
                      </select>
                    )}
                  </Field>

                  {notificationsEnabled ? (
                    <Field
                      label="Notification integration"
                      hint="Where VeriFix sends approval and remediation updates."
                    >
                      <select
                        value={notificationId}
                        onChange={(event) => setNotificationId(event.target.value)}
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
                </div>

                <div>
                  <Field
                    label="LLM integration"
                    hint="Used for triage, patching, and verification."
                  >
                    <div className="flex gap-2">
                      <select
                        value={llmId}
                        onChange={(event) => setLlmId(event.target.value)}
                        disabled={llm.length === 0}
                        className={inputClass}
                      >
                        <option value="">
                          {llm.length === 0
                            ? "No LLM integration yet"
                            : "Use environment fallback"}
                        </option>
                        {llm.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.name} ({item.provider})
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        onClick={() => setShowLlmForm((current) => !current)}
                        className={`${secondaryButtonClass} shrink-0`}
                      >
                        {showLlmForm ? "Close" : "Add LLM"}
                      </button>
                    </div>
                  </Field>

                  {showLlmForm ? (
                    <div className="mt-3 rounded-xl border border-cyan-500/20 bg-cyan-500/[0.03] p-4">
                      <h3 className="text-sm font-semibold text-slate-100">
                        Add an LLM integration
                      </h3>
                      <div className="mt-3 grid gap-3 sm:grid-cols-2">
                        <Field label="Name">
                          <input
                            value={llmName}
                            onChange={(event) => setLlmName(event.target.value)}
                            placeholder={`${llmProvider} production`}
                            className={inputClass}
                          />
                        </Field>
                        <Field label="Provider">
                          <select
                            value={llmProvider}
                            onChange={(event) =>
                              selectLlmProvider(event.target.value)
                            }
                            className={inputClass}
                          >
                            {LLM_PROVIDERS.map((provider) => (
                              <option key={provider.id} value={provider.id}>
                                {provider.label}
                              </option>
                            ))}
                          </select>
                        </Field>
                        <Field
                          label="Base URL"
                          hint="Auto-filled from the provider; override it for a proxy."
                        >
                          <input
                            value={llmBaseUrl}
                            onChange={(event) =>
                              setLlmBaseUrl(event.target.value)
                            }
                            placeholder="https://api.openai.com/v1"
                            spellCheck={false}
                            className={inputClass}
                          />
                        </Field>
                        <Field
                          label="API key"
                          hint={
                            selectedLlmProvider?.apiKeyRequired === false
                              ? "Not required for local Ollama."
                              : undefined
                          }
                        >
                          <input
                            type="password"
                            value={llmApiKey}
                            onChange={(event) => setLlmApiKey(event.target.value)}
                            placeholder="sk-…"
                            autoComplete="off"
                            className={inputClass}
                          />
                        </Field>
                        <Field
                          label="Fast model"
                          hint="Pick a provider suggestion or type a custom model ID."
                        >
                          <input
                            list="onboarding-llm-models"
                            value={llmFastModel}
                            onChange={(event) =>
                              setLlmFastModel(event.target.value)
                            }
                            placeholder={selectedLlmProvider?.models[0] ?? "custom-model"}
                            className={inputClass}
                          />
                        </Field>
                        <Field
                          label="Reasoning model"
                          hint="Pick a provider suggestion or type a custom model ID."
                        >
                          <input
                            list="onboarding-llm-models"
                            value={llmReasoningModel}
                            onChange={(event) =>
                              setLlmReasoningModel(event.target.value)
                            }
                            placeholder={selectedLlmProvider?.models[0] ?? "custom-model"}
                            className={inputClass}
                          />
                        </Field>
                        <datalist id="onboarding-llm-models">
                          {selectedLlmProvider?.models.map((model) => (
                            <option key={model} value={model} />
                          ))}
                        </datalist>
                      </div>
                      <button
                        type="button"
                        onClick={(event) => void createLlm(event)}
                        disabled={busy !== null}
                        className={`${primaryButtonClass} mt-4`}
                      >
                        {busy === "llm" ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : null}
                        Save LLM integration
                      </button>
                    </div>
                  ) : null}
                </div>

                <div className="flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-5">
                  <button
                    type="submit"
                    disabled={busy !== null || !projectName.trim()}
                    className={primaryButtonClass}
                  >
                    {busy === "project" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : null}
                    Create project
                  </button>
                  <span className="text-[11px] text-slate-600">
                    You can link or change integrations later in Manage.
                  </span>
                </div>
              </form>
            </section>
          ) : (
            <LoadingCard label="Redirecting to sign in…" />
          )}
        </div>
      </main>
    </div>
  );
}
