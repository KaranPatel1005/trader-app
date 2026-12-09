import { env } from "./env";
import { supabase } from "./supabase";

// Where the practice exchange is. NEXT_PUBLIC_BACKEND_URL wins (local development);
// otherwise the backend publishes its tunnel address in backend_endpoint (row id 1), read
// once and cached. One read is shared by every caller that asks while it is in flight.

let cached: Promise<string> | null = null;

function clean(url: string): string {
  return url.trim().replace(/\/+$/, "");
}

async function readRow(): Promise<string> {
  const { data, error } = await supabase
    .from("backend_endpoint")
    .select("url")
    .eq("id", 1)
    .single();
  const url = (data as { url?: unknown } | null)?.url;
  if (error || typeof url !== "string" || !url.trim()) {
    throw new Error("The practice exchange address is not published");
  }
  return clean(url);
}

export function getBackendUrl(): Promise<string> {
  if (env.backendUrl) return Promise.resolve(clean(env.backendUrl));
  if (cached === null) {
    const read = readRow();
    cached = read;
    // A failed read is not cached: the next call tries again.
    read.catch(() => {
      if (cached === read) cached = null;
    });
  }
  return cached;
}

/** Drop the cached address and read it again (after a network failure). */
export function refreshBackendUrl(): Promise<string> {
  cached = null;
  return getBackendUrl();
}

/** Test hook: forget the cached address without reading it again. */
export function resetEndpointForTests(): void {
  cached = null;
}
