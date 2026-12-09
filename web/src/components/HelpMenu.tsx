"use client";

import { useRouter } from "next/navigation";

export default function HelpMenu() {
  const router = useRouter();
  return (
    <details>
      <summary>Help</summary>
      <div role="menu" style={{ position: "absolute", right: "1rem", background: "#fff", border: "1px solid #ddd", padding: "0.4rem" }}>
        <button type="button" role="menuitem" onClick={() => router.push("/play?tour=1")}>
          Replay the playground tour
        </button>
      </div>
    </details>
  );
}
