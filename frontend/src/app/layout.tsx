import type { Metadata } from "next";
import type { ReactNode } from "react";

import "@xyflow/react/dist/style.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "VeriFix — Incident Remediation Copilot",
  description:
    "Ingest Sentry or OTLP errors, reproduce them in an isolated sandbox, verify a patch against tests, and open a draft PR for human review.",
  applicationName: "VeriFix",
  icons: {
    icon: [
      { url: "/icon.svg", type: "image/svg+xml" },
      { url: "/favicon.ico", sizes: "16x16 32x32 48x48" },
    ],
    apple: "/apple-icon.png",
  },
  openGraph: {
    title: "VeriFix — Incident Remediation Copilot",
    description:
      "Reproduce production incidents in an isolated sandbox, verify the patch against tests, and open a draft PR for human review.",
    siteName: "VeriFix",
    images: [{ url: "/brand/verifix-logo-on-dark-1024.png", width: 1024, height: 248 }],  },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" data-scroll-behavior="smooth">
      <body className="min-h-screen bg-[#050912] text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
