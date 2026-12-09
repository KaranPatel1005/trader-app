import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  users: vi.fn(),
  disable: vi.fn(),
  enable: vi.fn(),
  remove: vi.fn(),
}));

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => (
    <a href={href}>{children}</a>
  ),
}));
vi.mock("@/lib/session", () => ({
  useMe: () => ({ me: { profile: { id: "me", role: "super_admin" } }, reload: vi.fn() }),
}));
vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    detail: string;
    constructor(status: number, detail: string) {
      super(detail);
      this.status = status;
      this.detail = detail;
    }
  }
  return { ApiError, admin: h };
});

import UsersPage from "./page";

function user(id: string, name: string, extra = {}) {
  return {
    id,
    name,
    email: `${name.toLowerCase()}@x.in`,
    role: "learner",
    disabled: false,
    disclaimer_accepted_at: "t",
    active_wallet: { cash: 90000, start_amount: 100000, free_cash: 88000 },
    reset_count: 1,
    open_orders: 2,
    ...extra,
  };
}

beforeEach(() => {
  Object.values(h).forEach((f) => f.mockReset());
  h.users.mockResolvedValue([
    user("me", "Boss", { role: "super_admin" }),
    user("u1", "Asha"),
  ]);
});

describe("admin users", () => {
  it("own row has no action buttons, other rows do", async () => {
    render(<UsersPage />);
    const own = (await screen.findByText("boss@x.in")).closest("tr")!;
    expect(within(own).queryByRole("button")).toBeNull();
    const other = screen.getByText("asha@x.in").closest("tr")!;
    expect(within(other).getAllByRole("button").length).toBeGreaterThan(0);
  });

  it("Delete stays disabled until DELETE is typed", async () => {
    h.remove.mockResolvedValue({ removed: true, wallets_removed: 1 });
    render(<UsersPage />);
    const row = (await screen.findByText("asha@x.in")).closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: "Delete" }));
    expect(
      screen.getByText("Type DELETE to remove Asha and all their practice data."),
    ).toBeInTheDocument();
    const go = screen.getByRole("button", { name: "Confirm delete" });
    expect(go).toBeDisabled();
    const input = screen.getByLabelText("Confirmation");
    await userEvent.type(input, "delete");
    expect(go).toBeDisabled();
    await userEvent.clear(input);
    await userEvent.type(input, "DELETE");
    expect(go).toBeEnabled();
    await userEvent.click(go);
    await waitFor(() => expect(h.remove).toHaveBeenCalledWith("u1"));
    await waitFor(() => expect(h.users).toHaveBeenCalledTimes(2));
  });

  it("Disable calls admin.disable(id) and reloads", async () => {
    h.disable.mockResolvedValue({});
    render(<UsersPage />);
    const row = (await screen.findByText("asha@x.in")).closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(h.disable).toHaveBeenCalledWith("u1"));
    await waitFor(() => expect(h.users).toHaveBeenCalledTimes(2));
  });
});
