export const PASSWORD_SHORT = "Use at least 8 characters";
export const PASSWORD_MISMATCH = "Passwords do not match";

/** The rule for a new password (welcome and profile): 8+ characters, typed twice. */
export function validateNewPassword(password: string, again: string): string | null {
  if (password.length < 8) return PASSWORD_SHORT;
  if (password !== again) return PASSWORD_MISMATCH;
  return null;
}
