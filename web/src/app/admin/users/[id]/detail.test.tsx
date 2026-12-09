import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({ user: vi.fn(), resetUserWallet: vi.fn(), id: "u1" }));

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href}>{children}</a>,
}));
vi.mock("next/navigation", () => ({ useParams: () => ({ id: h.id }) }));
vi.mock("@/lib/session", () => ({
  useMe: () => ({
    me: {
      profile: { id: "me", role: "super_admin" },
      wallet_limits: { min: 10000, max: 10000000, presets: [50000, 100000] },
    },
    reload: vi.fn(),
  }),
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status = 0;
    detail = "";
  }
  return { ApiError, admin: { user: h.user, resetUserWallet: h.resetUserWallet } };
});

import DetailPage from "./page";

function detail(id: string) {
  return {
    profile: { id, name: "Asha", email: "a@x.in", role: "learner", disabled: false, disclaimer_accepted_at: "t" },
    wallets: [],
    orders: [],
    positions: [],
    holdings: [],
    lesson_progress: [],
  };
}

beforeEach(() => {
  h.user.mockReset();
  h.resetUserWallet.mockReset();
});

describe("admin user detail", () => {
  it("own id: no reset controls, points to /wallet", async () => {
    h.id = "me";
    h.user.mockResolvedValue(detail("me"));
    render(<DetailPage />);
    expect(await screen.findByRole("link", { name: "Wallet" })).toHaveAttribute("href", "/wallet");
    expect(screen.queryByRole("button", { name: "₹50,000" })).toBeNull();
  });

  it("another id: reset with Confirm calls admin.resetUserWallet", async () => {
    h.id = "u1";
    h.user.mockResolvedValue(detail("u1"));
    h.resetUserWallet.mockResolvedValue({});
    render(<DetailPage />);
    await userEvent.click(await screen.findByRole("button", { name: "₹50,000" }));
    expect(h.resetUserWallet).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(h.resetUserWallet).toHaveBeenCalledWith("u1", 50000));
  });
});
