"use client";

import {
  Activity,
  Bell,
  Brain,
  FlaskConical,
  GitBranch,
  KeyRound,
  Loader2,
  Pencil,
  Plus,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { useIsDemoWorkspace } from "@/hooks/useIsDemoWorkspace";
import { useNotificationsEnabled } from "@/hooks/useNotificationsEnabled";
import { verifixApi } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import {
  DEFAULT_LLM_PROVIDER,
  LLM_PROVIDERS,
  findLlmProvider,
} from "@/lib/llmProviders";
import type {
  IntegrationCategory,
  IntegrationPayload,
  IntegrationRecord,
} from "@/lib/types";
import { StatusBadge } from "@/components/StatusBadge";
import { DemoModeNotice } from "@/components/DemoModeBadge";
import {
  Banner,
  Field,
  LoadingCard,
  dangerButtonClass,
  inputClass,
  messageFromError,
  primaryButtonClass,
  secondaryButtonClass,
} from "./ui";

type FieldSpec = {
  key: string;
  label: string;
  placeholder?: string;
  required?: boolean;
  secret?: boolean;
};

const CATEGORIES: Array<{
  id: IntegrationCategory;
  label: string;
  detail: string;
  Icon: typeof GitBranch;
}> = [
  { id: "vcs", label: "Version control", detail: "GitHub / GitLab", Icon: GitBranch },
  { id: "observability", label: "Observability", detail: "Sentry / logs", Icon: Activity },
  { id: "llm", label: "LLM", detail: "Models & keys", Icon: Brain },
  { id: "notifications", label: "Notifications", detail: "Slack / webhooks", Icon: Bell },
];

const FIELDS: Record<IntegrationCategory, FieldSpec[]> = {
  vcs: [
    { key: "name", label: "Name", placeholder: "GitHub production", required: true },
    { key: "provider", label: "Provider", placeholder: "github", required: true },
    { key: "api_url", label: "API URL", placeholder: "https://api.github.com", required: true },
    { key: "token", label: "Access token", placeholder: "ghp_…", required: true, secret: true },
  ],
  observability: [
    { key: "name", label: "Name", placeholder: "Sentry production", required: true },
    { key: "provider", label: "Provider", placeholder: "sentry", required: true },
    { key: "api_url", label: "API URL", placeholder: "https://sentry.io" },
    { key: "logs_url", label: "Logs URL", placeholder: "https://logs.example.com" },
    { key: "org_slug", label: "Organization slug", placeholder: "acme" },
    { key: "api_token", label: "API token", placeholder: "sntrys_…", secret: true },
    { key: "webhook_secret", label: "Webhook secret", placeholder: "Signing secret", secret: true },
  ],
  llm: [
    { key: "name", label: "Name", placeholder: "OpenAI production", required: true },
    { key: "provider", label: "Provider", placeholder: "openai", required: true },
    { key: "base_url", label: "Base URL", placeholder: "https://api.openai.com/v1" },
    { key: "fast_model", label: "Fast model", placeholder: "gpt-4.1-mini" },
    { key: "reasoning_model", label: "Reasoning model", placeholder: "gpt-4.1" },
    { key: "api_key", label: "API key", placeholder: "sk-…", secret: true },
  ],
  notifications: [
    { key: "name", label: "Name", placeholder: "SRE Slack", required: true },
    { key: "provider", label: "Provider", placeholder: "slack", required: true },
    { key: "webhook_url", label: "Webhook URL", placeholder: "https://hooks.slack.com/…", required: true, secret: true },
  ],
};

const DEFAULTS: Record<IntegrationCategory, Record<string, string>> = {
  vcs: { name: "", provider: "github", api_url: "https://api.github.com", token: "" },
  observability: {
    name: "",
    provider: "sentry",
    api_url: "https://sentry.io",
    logs_url: "",
    org_slug: "",
    api_token: "",
    webhook_secret: "",
  },
  llm: {
    name: "",
    provider: DEFAULT_LLM_PROVIDER.id,
    base_url: DEFAULT_LLM_PROVIDER.baseUrl,
    fast_model: "",
    reasoning_model: "",
    api_key: "",
  },
  notifications: { name: "", provider: "slack", webhook_url: "" },
};

function buildPayload(
  category: IntegrationCategory,
  form: Record<string, string>,
  editing: boolean,
): IntegrationPayload {
  const name = form.name.trim();
  const provider = form.provider.trim();
  if (category === "vcs") {
    return {
      name,
      provider,
      api_url: form.api_url.trim(),
      ...(!editing || form.token ? { token: form.token } : {}),
    };
  }
  if (category === "observability") {
    return {
      name,
      provider,
      api_url: form.api_url.trim() || null,
      logs_url: form.logs_url.trim() || null,
      org_slug: form.org_slug.trim() || null,
      ...(form.api_token ? { api_token: form.api_token } : {}),
      ...(form.webhook_secret ? { webhook_secret: form.webhook_secret } : {}),
    };
  }
  if (category === "llm") {
    return {
      name,
      provider,
      base_url: form.base_url.trim() || null,
      fast_model: form.fast_model.trim(),
      reasoning_model: form.reasoning_model.trim(),
      ...(form.api_key ? { api_key: form.api_key } : {}),
    };
  }
  return {
    name,
    provider,
    ...(form.webhook_url ? { webhook_url: form.webhook_url } : {}),
  };
}

function endpointLabel(item: IntegrationRecord, category: IntegrationCategory): string {
  if (category === "vcs" && "api_url" in item) return item.api_url ?? item.provider;
  if (category === "observability") {
    if ("api_url" in item && item.api_url) return item.api_url;
    if ("logs_url" in item && item.logs_url) return item.logs_url;
    if ("org_slug" in item && item.org_slug) return item.org_slug;
  }
  if (category === "llm" && "base_url" in item && item.base_url) return item.base_url;
  return item.provider;
}

function secretHint(item: IntegrationRecord): string | null {
  if ("token_hint" in item && item.token_hint) return item.token_hint;
  if ("api_key_hint" in item && item.api_key_hint) return item.api_key_hint;
  if ("webhook_hint" in item && item.webhook_hint) return item.webhook_hint;
  return null;
}

export function IntegrationManager() {
  const [category, setCategory] = useState<IntegrationCategory>("vcs");
  const [items, setItems] = useState<IntegrationRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<IntegrationRecord | null>(null);
  const [form, setForm] = useState<Record<string, string>>(DEFAULTS.vcs);
  const isDemo = useIsDemoWorkspace();
  const notificationsEnabled = useNotificationsEnabled();
  const categories = notificationsEnabled
    ? CATEGORIES
    : CATEGORIES.filter((entry) => entry.id !== "notifications");

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const data = await verifixApi.listIntegrations(category);
      setItems(data);
      if (!silent) setError(null);
    } catch (requestError) {
      if (!silent) setError(messageFromError(requestError));
    } finally {
      if (!silent) setLoading(false);
    }
  }, [category]);

  useEffect(() => {
    if (category === "notifications" && !notificationsEnabled) {
      setCategory("vcs");
      return;
    }
    setFormOpen(false);
    setEditing(null);
    setForm(DEFAULTS[category]);
    void load();
  }, [category, load, notificationsEnabled]);

  const openCreate = () => {
    setEditing(null);
    setForm(DEFAULTS[category]);
    setFormOpen(true);
    setError(null);
  };

  const openEdit = (item: IntegrationRecord) => {
    const next = { ...DEFAULTS[category] };
    for (const field of FIELDS[category]) {
      if (field.secret) continue;
      const value = (item as unknown as Record<string, unknown>)[field.key];
      next[field.key] = typeof value === "string" ? value : "";
    }
    setEditing(item);
    setForm(next);
    setFormOpen(true);
    setError(null);
  };

  const closeForm = () => {
    setFormOpen(false);
    setEditing(null);
    setForm(DEFAULTS[category]);
  };

  const selectLlmProvider = (providerId: string) => {
    const provider = findLlmProvider(providerId);
    setForm((current) => ({
      ...current,
      provider: providerId,
      base_url: provider?.baseUrl ?? "",
      fast_model: provider?.models.includes(current.fast_model)
        ? current.fast_model
        : "",
      reasoning_model: provider?.models.includes(current.reasoning_model)
        ? current.reasoning_model
        : "",
    }));
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy("save");
    setError(null);
    setNotice(null);
    try {
      const payload = buildPayload(category, form, editing !== null);
      if (editing) {
        await verifixApi.updateIntegration(category, editing.id, payload);
        setNotice("Integration updated");
      } else {
        await verifixApi.createIntegration(category, payload);
        setNotice("Integration created");
      }
      closeForm();
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const test = async (item: IntegrationRecord) => {
    setBusy(`test:${item.id}`);
    setError(null);
    setNotice(null);
    try {
      const result = await verifixApi.testIntegration(category, item.id);
      if (result.ok) {
        setNotice(`${item.name}: ${result.message}`);
      } else {
        setError(`${item.name}: ${result.message}`);
      }
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (item: IntegrationRecord) => {
    if (!window.confirm(`Delete integration "${item.name}"?`)) return;
    setBusy(`delete:${item.id}`);
    setError(null);
    setNotice(null);
    try {
      await verifixApi.deleteIntegration(category, item.id);
      setNotice("Integration deleted");
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const activeCategory = CATEGORIES.find((entry) => entry.id === category)!;
  const selectedLlmProvider = findLlmProvider(form.provider);
  const llmModels = category === "llm" ? selectedLlmProvider?.models ?? [] : [];

  const connect = async (kind: "github" | "sentry") => {
    setBusy(`connect:${kind}`);
    setError(null);
    setNotice(null);
    try {
      const { install_url } =
        kind === "github"
          ? await verifixApi.githubInstallUrl()
          : await verifixApi.sentryInstallUrl();
      window.location.assign(install_url);
    } catch (requestError) {
      setError(messageFromError(requestError));
      setBusy(null);
    }
  };

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-4 py-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-200">Integrations</h2>
          <p className="mt-0.5 text-[11px] text-slate-500">
            Credentials are encrypted at rest and returned only as hints.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void connect("github")}
            disabled={busy !== null || isDemo}
            className={secondaryButtonClass}
          >
            {busy === "connect:github" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <GitBranch className="h-3.5 w-3.5" />
            )}
            Connect GitHub
          </button>
          <button
            type="button"
            onClick={() => void connect("sentry")}
            disabled={busy !== null || isDemo}
            className={secondaryButtonClass}
          >
            {busy === "connect:sentry" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Activity className="h-3.5 w-3.5" />
            )}
            Connect Sentry
          </button>
          <button
            type="button"
            onClick={openCreate}
            disabled={isDemo}
            className={`${primaryButtonClass} disabled:opacity-50`}
          >
            <Plus className="h-3.5 w-3.5" />
            New integration
          </button>
        </div>
      </div>

      {isDemo ? (
        <div className="border-b border-slate-800/80 px-4 py-3">
          <DemoModeNotice />
        </div>
      ) : null}

      <div
        className={`grid gap-1 border-b border-slate-800/80 bg-slate-900/30 p-2 ${
          categories.length === 4 ? "sm:grid-cols-4" : "sm:grid-cols-3"
        }`}
      >
        {categories.map(({ id, label, detail, Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setCategory(id)}
            aria-pressed={category === id}
            className={`flex items-center gap-2 rounded-xl px-3 py-2 text-left transition ${
              category === id
                ? "bg-slate-800 text-slate-100"
                : "text-slate-500 hover:bg-slate-900 hover:text-slate-300"
            }`}
          >
            <Icon className={`h-4 w-4 ${category === id ? "text-cyan-300" : ""}`} />
            <span className="min-w-0">
              <span className="block text-xs font-medium">{label}</span>
              <span className="block truncate text-[10px] text-slate-600">{detail}</span>
            </span>
          </button>
        ))}
      </div>

      <div className="space-y-4 p-4">
        {error ? (
          <Banner tone="error" message={error} onDismiss={() => setError(null)} />
        ) : null}
        {notice ? (
          <Banner tone="success" message={notice} onDismiss={() => setNotice(null)} />
        ) : null}

        {formOpen ? (
          <form
            onSubmit={(event) => void save(event)}
            className="rounded-xl border border-cyan-500/20 bg-cyan-500/[0.03] p-4"
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  {editing ? "Edit integration" : "New integration"}
                </h3>
                <p className="mt-0.5 text-[11px] text-slate-500">
                  {activeCategory.label} · {activeCategory.detail}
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

            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              {FIELDS[category].map((field) => {
                const hintValue = editing ? secretHint(editing) : null;
                const hint =
                  category === "llm" && field.key === "base_url"
                    ? "Auto-filled from the provider; override it for a proxy."
                    : category === "llm" &&
                        (field.key === "fast_model" || field.key === "reasoning_model")
                      ? "Pick a provider suggestion or type a custom model ID."
                      : category === "llm" && field.key === "api_key" &&
                          selectedLlmProvider?.apiKeyRequired === false
                        ? "Not required for local Ollama."
                        : field.secret && editing
                          ? hintValue
                            ? `Stored: ${hintValue}. Leave blank to keep it.`
                            : "Leave blank to keep the stored secret."
                          : undefined;
                const isLlmProvider = category === "llm" && field.key === "provider";
                const isLlmModel =
                  category === "llm" &&
                  (field.key === "fast_model" || field.key === "reasoning_model");
                return (
                  <Field key={field.key} label={field.label} hint={hint}>
                    {isLlmProvider ? (
                      <select
                        value={form.provider ?? ""}
                        onChange={(event) => selectLlmProvider(event.target.value)}
                        required={Boolean(field.required)}
                        className={inputClass}
                      >
                        {!selectedLlmProvider && form.provider ? (
                          <option value={form.provider}>{form.provider} (unsupported)</option>
                        ) : null}
                        {LLM_PROVIDERS.map((provider) => (
                          <option key={provider.id} value={provider.id}>
                            {provider.label}
                          </option>
                        ))}
                      </select>
                    ) : isLlmModel ? (
                      <input
                        list="manage-llm-models"
                        value={form[field.key] ?? ""}
                        onChange={(event) =>
                          setForm((current) => ({
                            ...current,
                            [field.key]: event.target.value,
                          }))
                        }
                        placeholder={llmModels[0] ?? "custom-model"}
                        autoComplete="off"
                        spellCheck={false}
                        className={inputClass}
                      />
                    ) : (
                      <input
                        type={field.secret ? "password" : "text"}
                        value={form[field.key] ?? ""}
                        onChange={(event) =>
                          setForm((current) => ({
                            ...current,
                            [field.key]: event.target.value,
                          }))
                        }
                        placeholder={
                          field.secret && editing
                            ? "Leave blank to keep current value"
                            : field.placeholder
                        }
                        required={Boolean(field.required && (!editing || !field.secret))}
                        autoComplete="off"
                        spellCheck={false}
                        className={inputClass}
                      />
                    )}
                  </Field>
                );
              })}
              {category === "llm" ? (
                <datalist id="manage-llm-models">
                  {llmModels.map((model) => (
                    <option key={model} value={model} />
                  ))}
                </datalist>
              ) : null}
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button type="submit" disabled={busy !== null} className={primaryButtonClass}>
                {busy === "save" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                {editing ? "Save changes" : "Create integration"}
              </button>
              <button type="button" onClick={closeForm} className={secondaryButtonClass}>
                Cancel
              </button>
            </div>
          </form>
        ) : null}

        {loading ? (
          <LoadingCard label={`Loading ${activeCategory.label.toLowerCase()} integrations…`} />
        ) : items.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center">
            <p className="text-sm font-medium text-slate-300">
              No {activeCategory.label.toLowerCase()} integrations
            </p>
            <p className="mt-1 text-xs text-slate-500">
              Create one to link projects and use the resolved configuration.
            </p>
          </div>
        ) : (
          <div className="grid gap-3 lg:grid-cols-2">
            {items.map((item) => (
              <article
                key={item.id}
                className="rounded-xl border border-slate-800/80 bg-slate-900/40 p-4"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="truncate text-sm font-semibold text-slate-100">
                        {item.name}
                      </h3>
                      <span className="rounded-md bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase tracking-wider text-slate-400">
                        {item.provider}
                      </span>
                    </div>
                    <p className="mt-1 truncate font-mono text-[10px] text-slate-500">
                      {endpointLabel(item, category)}
                    </p>
                  </div>
                  {"last_test_status" in item && item.last_test_status ? (
                    <StatusBadge status={item.last_test_status} />
                  ) : null}
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-2 text-[10px] text-slate-500">
                  {secretHint(item) ? (
                    <span className="inline-flex items-center gap-1 rounded-md bg-slate-950 px-2 py-1 font-mono">
                      <KeyRound className="h-3 w-3" />
                      {secretHint(item)}
                    </span>
                  ) : (
                    <span className="rounded-md bg-slate-950 px-2 py-1">No credential stored</span>
                  )}
                  {"last_tested_at" in item && item.last_tested_at ? (
                    <span>Tested {relativeTime(item.last_tested_at)}</span>
                  ) : null}
                  {category === "observability" && "has_webhook_secret" in item ? (
                    <span>{item.has_webhook_secret ? "Webhook secret stored" : "No webhook secret"}</span>
                  ) : null}
                  {category === "llm" && "fast_model" in item ? (
                    <span>
                      {item.fast_model || "fast model unset"} /{" "}
                      {item.reasoning_model || "reasoning model unset"}
                    </span>
                  ) : null}
                </div>

                <div className="mt-4 flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => void test(item)}
                    disabled={busy !== null || isDemo}
                    className={secondaryButtonClass}
                  >
                    {busy === `test:${item.id}` ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <FlaskConical className="h-3.5 w-3.5" />
                    )}
                    Test
                  </button>
                  <button
                    type="button"
                    onClick={() => openEdit(item)}
                    disabled={busy !== null || isDemo}
                    className={secondaryButtonClass}
                  >
                    <Pencil className="h-3.5 w-3.5" />
                    Edit
                  </button>
                  <button
                    type="button"
                    onClick={() => void remove(item)}
                    disabled={busy !== null || isDemo}
                    className={dangerButtonClass}
                  >
                    {busy === `delete:${item.id}` ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Trash2 className="h-3.5 w-3.5" />
                    )}
                    Delete
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
