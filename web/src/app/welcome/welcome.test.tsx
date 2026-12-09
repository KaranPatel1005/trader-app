import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  session: null as { access_token: string } | null,
  updateUser: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));
vi.mock("@/lib/api", () => ({ me: vi.fn(async () => new Promise(() => {})) }));
vi.mock("@/lib/supabase", () => ({
  supabase: {
    auth: {
      getSession: vi.fn(async () => ({ data: { session: h.session }, error: null })),
      onAuthStateChange: vi.fn(() => ({ data: { subscription: { unsubscribe: vi.fn() } } })),
      updateUser: h.updateUser,
    },
  },
}));

import { SessionProvider } from "@/lib/session";
import WelcomePage from "./page";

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
});
