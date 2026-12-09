"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import HelpMenu from "@/components/HelpMenu";
import { useMe } from "@/lib/session";

const LINKS: [string, string][] = [
  ["/", "Home"],
  ["/play", "Play"],
  ["/trades", "Trades"],
  ["/wallet", "Wallet"],
  ["/profile", "Profile"],
];

/** The frame for signed-in pages. `help` is the slot Task 10 fills with the Help menu. */
export default function AppShell({ children, help = <HelpMenu /> }: { children: ReactNode; help?: ReactNode }) {
  const { me } = useMe();
  const isAdmin = me?.profile.role === "super_admin";
  return (
    <div>
      <nav
        aria-label="Main"
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: "0.75rem 1rem",
          padding: "0.75rem 1rem",
          borderBottom: "1px solid #ddd",
          alignItems: "center",
        }}
      >
        {LINKS.map(([href, label]) => (
          <Link key={href} href={href}>
            {label}
          </Link>
        ))}
        {isAdmin && <Link href="/admin">Admin</Link>}
        <span data-slot="help" style={{ marginLeft: "auto" }}>
          {help}
        </span>
      </nav>
      <div style={{ padding: "1rem" }}>{children}</div>
    </div>
  );
}
