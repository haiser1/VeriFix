"use client";

import {
  Box,
  Loader2,
  Pencil,
  Play,
  Plus,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { DemoModeNotice } from "@/components/DemoModeBadge";
import { useIsDemoWorkspace } from "@/hooks/useIsDemoWorkspace";
import { verifixApi } from "@/lib/api";
import { relativeTime, shortId } from "@/lib/format";
import type {
  SandboxEcosystem,
  SandboxPreset,
  SandboxProfile,
  SandboxProfilePayload,
} from "@/lib/types";
import { StatusBadge } from "@/components/StatusBadge";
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

const BASE_IMAGES: Record<SandboxEcosystem, string[]> = {
  python: ["python:3.12-slim", "python:3.11-slim"],
  node: ["node:20-alpine", "node:22-alpine"],
  go: ["golang:1.22-alpine", "golang:1.23-alpine"],
};

const DEFAULT_COMMANDS: Record<SandboxEcosystem, string> = {
  python: "python -m pytest -q",
  node: "npm test",
  go: "go test ./...",
};

type SandboxFormState = {
  name: string;
  ecosystem: SandboxEcosystem;
  base_image: string;
  system_packages: string;
  language_packages: string;
  default_test_command: string;
  memory_limit_mb: string;
  timeout_seconds: string;
};

const EMPTY_FORM: SandboxFormState = {
  name: "",
  ecosystem: "python",
  base_image: BASE_IMAGES.python[0],
  system_packages: "",
  language_packages: "",
  default_test_command: DEFAULT_COMMANDS.python,
  memory_limit_mb: "512",
  timeout_seconds: "30",
};

function parsePackages(value: string): string[] {
  return value
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function toForm(profile: SandboxProfile): SandboxFormState {
  return {
    name: profile.name,
    ecosystem: profile.ecosystem,
    base_image: profile.base_image,
    system_packages: profile.system_packages.join(", "),
    language_packages: profile.language_packages.join(", "),
    default_test_command: profile.default_test_command,
    memory_limit_mb: String(profile.memory_limit_mb),
    timeout_seconds: String(profile.timeout_seconds),
  };
}

function toPayload(form: SandboxFormState): SandboxProfilePayload {
  return {
    name: form.name.trim(),
    ecosystem: form.ecosystem,
    base_image: form.base_image,
    system_packages: parsePackages(form.system_packages),
    language_packages: parsePackages(form.language_packages),
    default_test_command: form.default_test_command.trim(),
    memory_limit_mb: Number(form.memory_limit_mb),
    timeout_seconds: Number(form.timeout_seconds),
  };
}

export function SandboxManager() {
  const isDemo = useIsDemoWorkspace();
  const [profiles, setProfiles] = useState<SandboxProfile[]>([]);
  const [presets, setPresets] = useState<SandboxPreset[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<SandboxProfile | null>(null);
  const [form, setForm] = useState<SandboxFormState>(EMPTY_FORM);

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const [profileList, presetList] = await Promise.all([
        verifixApi.listSandboxProfiles(),
        verifixApi.listSandboxPresets(),
      ]);
      setProfiles(profileList);
      setPresets(presetList);
      if (!silent) setError(null);
    } catch (requestError) {
      if (!silent) setError(messageFromError(requestError));
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const hasBuilding = profiles.some(
    (profile) => profile.build_status === "building",
  );

  useEffect(() => {
    if (!hasBuilding) return;
    const timer = window.setInterval(() => {
      void load(true);
    }, 2500);
    return () => window.clearInterval(timer);
  }, [hasBuilding, load]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
    setError(null);
  };

  const openEdit = (profile: SandboxProfile) => {
    setEditing(profile);
    setForm(toForm(profile));
    setFormOpen(true);
    setError(null);
  };

  const applyPreset = (preset: SandboxPreset) => {
    setEditing(null);
    setForm({
      name: preset.name,
      ecosystem: preset.ecosystem,
      base_image: preset.base_image,
      system_packages: preset.system_packages.join(", "),
      language_packages: preset.language_packages.join(", "),
      default_test_command: preset.default_test_command,
      memory_limit_mb: String(preset.memory_limit_mb),
      timeout_seconds: String(preset.timeout_seconds),
    });
    setFormOpen(true);
    setError(null);
  };

  const closeForm = () => {
    setFormOpen(false);
    setEditing(null);
    setForm(EMPTY_FORM);
  };

  const update = <Key extends keyof SandboxFormState>(
    field: Key,
    value: SandboxFormState[Key],
  ) => {
    setForm((current) => ({ ...current, [field]: value }));
  };

  const changeEcosystem = (ecosystem: SandboxEcosystem) => {
    setForm((current) => ({
      ...current,
      ecosystem,
      base_image: BASE_IMAGES[ecosystem][0],
      default_test_command: DEFAULT_COMMANDS[ecosystem],
    }));
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy("save");
    setError(null);
    setNotice(null);
    try {
      if (editing) {
        await verifixApi.updateSandboxProfile(editing.id, toPayload(form));
        setNotice("Sandbox profile updated");
      } else {
        await verifixApi.createSandboxProfile(toPayload(form));
        setNotice("Sandbox profile created");
      }
      closeForm();
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const build = async (profile: SandboxProfile) => {
    setBusy(`build:${profile.id}`);
    setError(null);
    setNotice(null);
    try {
      const updated = await verifixApi.buildSandboxProfile(
        profile.id,
        profile.build_status === "ready",
      );
      setProfiles((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      setNotice(`Building ${profile.name}`);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (profile: SandboxProfile) => {
    if (
      !window.confirm(
        `Delete sandbox profile "${profile.name}"? Projects linked to it will fall back to auto-detection.`,
      )
    ) {
      return;
    }
    setBusy(`delete:${profile.id}`);
    setError(null);
    setNotice(null);
    try {
      await verifixApi.deleteSandboxProfile(profile.id);
      setNotice("Sandbox profile deleted");
      await load(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-4 py-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-200">Sandbox profiles</h2>
          <p className="mt-0.5 text-[11px] text-slate-500">
            Built images run offline as non-root with fixed resource limits.
          </p>
        </div>
        <button
          type="button"
          onClick={openCreate}
          disabled={isDemo}
          className={primaryButtonClass}
        >
          <Plus className="h-3.5 w-3.5" />
          New profile
        </button>
      </div>

      {isDemo ? (
        <div className="border-b border-slate-800/80 px-4 py-3">
          <DemoModeNotice action="create sandbox profiles" />
        </div>
      ) : null}

      <div className="space-y-4 p-4">
        {error ? (
          <Banner tone="error" message={error} onDismiss={() => setError(null)} />
        ) : null}
        {notice ? (
          <Banner tone="success" message={notice} onDismiss={() => setNotice(null)} />
        ) : null}

        {presets.length ? (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-500">
              Presets
            </span>
            {presets.map((preset) => (
              <button
                key={preset.key}
                type="button"
                onClick={() => applyPreset(preset)}
                disabled={isDemo}
                className="rounded-full border border-slate-800 bg-slate-900/70 px-2.5 py-1 text-[10px] text-slate-400 transition hover:border-cyan-500/40 hover:text-cyan-200 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {preset.name}
              </button>
            ))}
          </div>
        ) : null}

        {!isDemo && formOpen ? (
          <form
            onSubmit={(event) => void save(event)}
            className="rounded-xl border border-cyan-500/20 bg-cyan-500/[0.03] p-4"
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  {editing ? "Edit sandbox profile" : "New sandbox profile"}
                </h3>
                <p className="mt-0.5 text-[11px] text-slate-500">
                  Changing the image or packages marks the profile for rebuild.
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
                  placeholder="orders-api Python"
                  required
                  className={inputClass}
                />
              </Field>
              <Field label="Ecosystem">
                <select
                  value={form.ecosystem}
                  onChange={(event) =>
                    changeEcosystem(event.target.value as SandboxEcosystem)
                  }
                  className={inputClass}
                >
                  <option value="python">Python</option>
                  <option value="node">Node.js</option>
                  <option value="go">Go</option>
                </select>
              </Field>
              <Field label="Base image">
                <select
                  value={form.base_image}
                  onChange={(event) => update("base_image", event.target.value)}
                  className={inputClass}
                >
                  {BASE_IMAGES[form.ecosystem].map((image) => (
                    <option key={image} value={image}>
                      {image}
                    </option>
                  ))}
                </select>
              </Field>
              <Field
                label="System packages"
                hint="Comma or newline separated. Maximum 15."
              >
                <textarea
                  value={form.system_packages}
                  onChange={(event) => update("system_packages", event.target.value)}
                  rows={2}
                  placeholder="git, ca-certificates"
                  className={`${inputClass} resize-y font-mono text-xs`}
                />
              </Field>
              <Field
                label="Language packages"
                hint="Comma or newline separated. Maximum 25."
              >
                <textarea
                  value={form.language_packages}
                  onChange={(event) => update("language_packages", event.target.value)}
                  rows={2}
                  placeholder="pytest, httpx, pytest-asyncio"
                  className={`${inputClass} resize-y font-mono text-xs`}
                />
              </Field>
              <Field label="Memory limit (MB)" hint="128 to 2048.">
                <input
                  type="number"
                  min={128}
                  max={2048}
                  step={64}
                  value={form.memory_limit_mb}
                  onChange={(event) => update("memory_limit_mb", event.target.value)}
                  required
                  className={inputClass}
                />
              </Field>
              <Field label="Timeout (seconds)" hint="5 to 120.">
                <input
                  type="number"
                  min={5}
                  max={120}
                  value={form.timeout_seconds}
                  onChange={(event) => update("timeout_seconds", event.target.value)}
                  required
                  className={inputClass}
                />
              </Field>
              <Field
                label="Default test command"
                hint="No shell metacharacters."
                className="sm:col-span-2"
              >
                <input
                  value={form.default_test_command}
                  onChange={(event) =>
                    update("default_test_command", event.target.value)
                  }
                  placeholder="python -m pytest -q"
                  required
                  spellCheck={false}
                  className={`${inputClass} font-mono text-xs`}
                />
              </Field>
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button
                type="submit"
                disabled={busy !== null || isDemo}
                className={primaryButtonClass}
              >
                {busy === "save" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                {editing ? "Save changes" : "Create profile"}
              </button>
              <button type="button" onClick={closeForm} className={secondaryButtonClass}>
                Cancel
              </button>
            </div>
          </form>
        ) : null}

        {loading ? (
          <LoadingCard label="Loading sandbox profiles…" />
        ) : profiles.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center">
            <Box className="mx-auto h-6 w-6 text-slate-600" />
            <p className="mt-2 text-sm font-medium text-slate-300">
              No sandbox profiles
            </p>
            <p className="mt-1 text-xs text-slate-500">
              {isDemo
                ? "Sandbox profiles are read-only in the Demo Workspace."
                : "Start from a preset or create a custom ecosystem image."}
            </p>
          </div>
        ) : (
          <div className="grid gap-3 xl:grid-cols-2">
            {profiles.map((profile) => {
              const building = profile.build_status === "building";
              return (
                <article
                  key={profile.id}
                  className="rounded-xl border border-slate-800/80 bg-slate-900/40 p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold text-slate-100">
                          {profile.name}
                        </h3>
                        <StatusBadge
                          status={profile.build_status}
                          pulse={building}
                        />
                      </div>
                      <p className="mt-1 font-mono text-[10px] text-slate-500">
                        {profile.ecosystem} · {profile.base_image} ·{" "}
                        {profile.memory_limit_mb} MB · {profile.timeout_seconds}s
                      </p>
                    </div>
                  </div>

                  <div className="mt-3 space-y-2 text-[10px] text-slate-500">
                    <p className="truncate rounded-md bg-slate-950 px-2 py-1 font-mono text-slate-300">
                      {profile.default_test_command}
                    </p>
                    {profile.system_packages.length ? (
                      <p>
                        <span className="text-slate-600">system:</span>{" "}
                        {profile.system_packages.join(", ")}
                      </p>
                    ) : null}
                    {profile.language_packages.length ? (
                      <p>
                        <span className="text-slate-600">language:</span>{" "}
                        {profile.language_packages.join(", ")}
                      </p>
                    ) : null}
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded bg-slate-950 px-1.5 py-0.5 font-mono">
                        {shortId(profile.config_hash, 12)}
                      </span>
                      {profile.cached_image_tag ? (
                        <span className="truncate font-mono">
                          {profile.cached_image_tag}
                        </span>
                      ) : (
                        <span>not built</span>
                      )}
                      {profile.last_built_at ? (
                        <span>built {relativeTime(profile.last_built_at)}</span>
                      ) : null}
                    </div>
                    {profile.build_error ? (
                      <p className="rounded-md border border-rose-500/20 bg-rose-500/[0.06] px-2 py-1 text-rose-300">
                        {profile.build_error}
                      </p>
                    ) : null}
                  </div>

                  <div className="mt-4 flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() => void build(profile)}
                      disabled={busy !== null || building || isDemo}
                      className={secondaryButtonClass}
                    >
                      {busy === `build:${profile.id}` || building ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Play className="h-3.5 w-3.5" />
                      )}
                      {building
                        ? "Building"
                        : profile.build_status === "ready"
                          ? "Rebuild"
                          : "Build"}
                    </button>
                    <button
                      type="button"
                      onClick={() => openEdit(profile)}
                      disabled={busy !== null || isDemo}
                      className={secondaryButtonClass}
                    >
                      <Pencil className="h-3.5 w-3.5" />
                      Edit
                    </button>
                    <button
                      type="button"
                      onClick={() => void remove(profile)}
                      disabled={busy !== null || isDemo}
                      className={dangerButtonClass}
                    >
                      {busy === `delete:${profile.id}` ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Trash2 className="h-3.5 w-3.5" />
                      )}
                      Delete
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
