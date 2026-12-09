// Only these three NEXT_PUBLIC_* names ever reach the browser. Each must be read
// as a literal property so Next can inline it. Missing values fall back to ""
// (or null) so the build never throws; supabase.ts fails only when used.
export const env: {
  supabaseUrl: string;
  supabaseKey: string;
  backendUrl: string | null;
} = {
  supabaseUrl: process.env.NEXT_PUBLIC_SUPABASE_URL ?? "",
  supabaseKey: process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY ?? "",
  backendUrl: process.env.NEXT_PUBLIC_BACKEND_URL || null,
};
