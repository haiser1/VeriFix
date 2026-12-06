export default function HomePage() {
  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col justify-center gap-8 px-6 py-16">
      <p className="text-sm font-semibold uppercase tracking-[0.3em] text-cyan-400">
        VeriFix
      </p>
      <h1 className="text-4xl font-semibold leading-tight sm:text-5xl">
        Self-healing incident triage for production teams.
      </h1>
      <p className="max-w-2xl text-lg text-slate-400">
        The command center, live agent graph, and approval dashboard arrive in
        Phase 4. The ingestion API is live now at{" "}
        <code className="rounded bg-slate-800 px-2 py-1 text-sm text-cyan-300">
          POST /api/v1/webhooks/ingest
        </code>
        .
      </p>
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 text-sm text-slate-300">
        <p className="font-medium text-slate-100">Phase 1 status</p>
        <p className="mt-2 text-slate-400">
          Monorepo, seeded order and billing service, Sentry/OTel simulator,
          pre-LLM secret scrubbing, Redis deduplication, and PostgreSQL incident
          persistence are implemented.
        </p>
      </div>
    </main>
  );
}
