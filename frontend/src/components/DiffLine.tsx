export function DiffLine({ line }: { line: string }) {
  const className =
    line.startsWith("+++") || line.startsWith("---")
      ? "bg-slate-900/80 text-slate-400"
      : line.startsWith("@@")
        ? "bg-cyan-500/[0.06] text-cyan-300"
        : line.startsWith("+")
          ? "bg-emerald-500/[0.08] text-emerald-300"
          : line.startsWith("-")
            ? "bg-rose-500/[0.08] text-rose-300"
            : "text-slate-500";

  return <div className={`whitespace-pre px-3 ${className}`}>{line || " "}</div>;
}
