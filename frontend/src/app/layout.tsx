import type { Metadata } from "next";
import type { ReactNode } from "react";

import "@xyflow/react/dist/style.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "VeriFix — Incident Remediation Copilot",
  description:
    "Ingest Sentry or OTLP errors, reproduce them in an isolated sandbox, verify a patch against tests, and open a draft PR for human review.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-[#050912] text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
