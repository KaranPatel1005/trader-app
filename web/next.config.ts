import path from "node:path";
import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV !== "production";

function wsForm(url: string): string | null {
  try {
    const u = new URL(url);
    return `${u.protocol === "https:" ? "wss:" : "ws:"}//${u.host}`;
  } catch {
    return null;
  }
}

function origin(url: string | undefined): string[] {
  if (!url) return [];
  try {
    return [new URL(url).origin];
  } catch {
    return [];
  }
}

const backend = process.env.NEXT_PUBLIC_BACKEND_URL;
const connectSrc = [
  "'self'",
  ...origin(process.env.NEXT_PUBLIC_SUPABASE_URL),
  "https://*.trycloudflare.com",
  "wss://*.trycloudflare.com",
  ...origin(backend),
  ...(backend ? [wsForm(backend)].filter((s): s is string => s !== null) : []),
];

const csp = [
  "default-src 'self'",
  `connect-src ${connectSrc.join(" ")}`,
  "img-src 'self' data:",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "frame-ancestors 'none'",
].join("; ");

const nextConfig: NextConfig = {
  // `next dev` would otherwise write an AGENTS.md of agent-directed text on every run.
  agentRules: false,
  experimental: { agentUpgrade: false }, // and no upgrade reminders in that file either
  // The end-to-end tests run a second `next dev` (with no NEXT_PUBLIC_BACKEND_URL) beside the
  // first; Next allows one dev server per build folder, so that one gets its own. Unset: .next.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  // web/ is the app root (its package-lock.json); a stray lockfile in a parent folder is not.
  turbopack: { root: path.join(__dirname) },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: csp },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Content-Type-Options", value: "nosniff" },
        ],
      },
    ];
  },
};

export default nextConfig;
