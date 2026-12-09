"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import AppShell from "@/components/AppShell";
import { RequireStep } from "@/lib/session";

const LINKS: [string, string][] = [
  ["/admin/users", "Users"],
  ["/admin/invites", "Invites"],
  ["/admin/settings", "Settings"],
  ["/admin/feed", "Feed"],
  ["/admin/audit", "Audit"],
  ["/admin/outages", "Outages"],
  ["/admin/corporate-actions", "Corporate actions"],
];

export default function AdminLayout({ children }: { children: ReactNode }) {
  return (
    <RequireStep admin>
      <AppShell>
        <nav aria-label="Admin" style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem 1rem", marginBottom: "1rem" }}>
          {LINKS.map(([href, label]) => (
            <Link key={href} href={href}>
              {label}
            </Link>
          ))}
        </nav>
        {children}
      </AppShell>
    </RequireStep>
  );
}
