import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  session: null as { access_token: string } | null,
  updateUser: vi.fn(),
  me: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: h.replace, push: vi.fn() }),
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), me: h.me }));
vi.mock("@/lib/supabase", () => ({
  supabase: {
    auth: {
      getSession: vi.fn(async () => ({ data: { session: h.session }, error: null })),
      onAuthStateChange: vi.fn(() => ({ data: { subscription: { unsubscribe: vi.fn() } } })),
      updateUser: h.updateUser,
    },
  },
}));

import { ApiError } from "@/lib/api";
import { SessionProvider } from "@/lib/session";
import WelcomePage from "./page";

const OFFLINE = "Practice exchange offline. Lessons still work.";
const EXPIRED = "This invite link has expired or was already used. Ask the admin for a new one.";

function setup() {
  return render(
    <SessionProvider>
      <WelcomePage />
    </SessionProvider>,
  );
}

beforeEach(() => {
  h.session = null;
  h.updateUser.mockReset();
  h.me.mockReset();
  h.me.mockImplementation(async () => new Promise(() => {}));
  h.replace.mockClear();
  window.location.hash = "";
});

describe("welcome", () => {
  it("shows the expired copy and no password field for an error hash", async () => {
    window.location.hash = "#error=access_denied&error_code=otp_expired";
    setup();
    expect(await screen.findByText(EXPIRED)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /sign in/i })).toHaveAttribute("href", "/login");
    expect(screen.queryByLabelText("New password")).toBeNull();
  });

  it("shows the expired copy when there is no session", async () => {
    setup();
    expect(await screen.findByText(EXPIRED)).toBeInTheDocument();
  });

  it("refuses two different passwords", async () => {
    h.session = { access_token: "t" };
    setup();
    await userEvent.type(await screen.findByLabelText("New password"), "longenough1");
    await userEvent.type(screen.getByLabelText("Type it again"), "longenough2");
    await userEvent.click(screen.getByRole("button", { name: "Save password" }));
    expect(screen.getByText("Passwords do not match")).toBeInTheDocument();
    expect(h.updateUser).not.toHaveBeenCalled();
  });

  it("refuses a 7-character password", async () => {
    h.session = { access_token: "t" };
    setup();
    await userEvent.type(await screen.findByLabelText("New password"), "1234567");
    await userEvent.type(screen.getByLabelText("Type it again"), "1234567");
    await userEvent.click(screen.getByRole("button", { name: "Save password" }));
    await waitFor(() => expect(screen.getByText("Use at least 8 characters")).toBeInTheDocument());
    expect(h.updateUser).not.toHaveBeenCalled();
  });

  it("once the password is saved, an offline /me never shows the form again", async () => {
    h.session = { access_token: "t" };
    h.updateUser.mockResolvedValue({ error: null });
    setup();
    await userEvent.type(await screen.findByLabelText("New password"), "longenough1");
    await userEvent.type(screen.getByLabelText("Type it again"), "longenough1");
    h.me.mockReset();
    h.me.mockRejectedValue(new ApiError(0, OFFLINE));
    await userEvent.click(screen.getByRole("button", { name: "Save password" }));

    expect(await screen.findByText("Password saved.")).toBeInTheDocument();
    expect(screen.getByText(OFFLINE)).toBeInTheDocument();
    expect(screen.queryByLabelText("New password")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save password" })).toBeNull();
    expect(h.updateUser).toHaveBeenCalledTimes(1);

    h.me.mockResolvedValue({
      profile: { id: "u1", name: "A", email: "a@x.test", role: "learner", disabled: false, disclaimer_accepted_at: null },
      wallet: null,
      reset_count: 0,
      wallet_limits: { min: 10000, max: 10000000, presets: [50000] },
    });
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(h.replace).toHaveBeenCalledWith("/disclaimer"));
    expect(h.updateUser).toHaveBeenCalledTimes(1);
  });
});
