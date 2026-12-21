/**
 * Original VeriFix brand mark.
 *
 * An open verification ring (cyan -> emerald) enclosing a check, drawn as
 * hand-authored SVG geometry. It replaces the generic lucide `ShieldCheck`
 * glyph that previously stood in for the brand badge.
 *
 * The check inherits `currentColor` so it matches the surrounding badge
 * surface; the ring keeps its own gradient.
 */
export function VeriFixMark({
  className = "h-5 w-5",
}: {
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 64 64"
      aria-hidden
      className={className}
      fill="none"
    >
      <defs>
        <linearGradient id="vfMarkRing" x1="0.15" y1="0" x2="0.85" y2="1">
          <stop offset="0" stopColor="#22d3ee" />
          <stop offset="1" stopColor="#34d399" />
        </linearGradient>
      </defs>
      <path
        d="M52.85 22.28A23 23 0 1 1 37.95 9.78"
        stroke="url(#vfMarkRing)"
        strokeWidth="5.5"
        strokeLinecap="round"
      />
      <path
        d="M18.5 32.5l8.5 8.5L45.5 22.5"
        stroke="currentColor"
        strokeWidth="7"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
