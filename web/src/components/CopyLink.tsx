"use client";

import { useRef, useState } from "react";

/**
 * A one-time invite link: a read-only field plus Copy. The link lives only in the props of
 * this component (never in the URL, storage or console), so it disappears on unmount.
 * Without a clipboard the text is selected so the admin can copy it by hand.
 */
export default function CopyLink({ link }: { link: string }) {
  const ref = useRef<HTMLInputElement>(null);
  const [note, setNote] = useState<string | null>(null);

  async function copy() {
    try {
      if (!navigator.clipboard) throw new Error("no clipboard");
      await navigator.clipboard.writeText(link);
      setNote("Copied.");
    } catch {
      ref.current?.focus();
      ref.current?.select();
      setNote("Could not copy automatically. The link is selected; copy it yourself.");
    }
  }

  return (
    <div>
      <label>
        Invite link
        <br />
        <input
          ref={ref}
          type="text"
          readOnly
          value={link}
          onFocus={(e) => e.currentTarget.select()}
          style={{ width: "min(36rem, 100%)", padding: "0.5rem" }}
        />
      </label>{" "}
      <button type="button" onClick={() => void copy()}>
        Copy
      </button>
      <p>Send this link yourself. It works once and expires in 24 hours.</p>
      {note && <p role="status">{note}</p>}
    </div>
  );
}
