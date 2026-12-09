import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({
  invites: vi.fn(),
  createInvite: vi.fn(),
  freshLink: vi.fn(),
  revokeInvite: vi.fn(),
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

import { ApiError } from "@/lib/api";
import InvitesPage from "./page";

const INV = {
  id: "i1",
  email: "ravi@x.in",
  name: "Ravi",
  role: "learner",
  user_id: null,
  created_by: null,
  created_at: "2026-12-01T05:00:00Z",
  expires_at: "2026-12-02T05:00:00Z",
  accepted_at: null,
  revoked: false,
  expired: false,
};

let writeText: ReturnType<typeof vi.fn>;

beforeEach(() => {
  Object.values(h).forEach((f) => f.mockReset());
  h.invites.mockResolvedValue([]);
  writeText = vi.fn(async () => {});
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
});

async function fillAndCreate() {
  await userEvent.type(screen.getByLabelText("Name"), "Ravi");
  await userEvent.type(screen.getByLabelText("Email"), "ravi@x.in");
  await userEvent.click(screen.getByRole("button", { name: "Create invite" }));
}

describe("invites", () => {
  it("shows the created link once and Copy writes it to the clipboard", async () => {
    h.createInvite.mockResolvedValue({ invite: INV, link: "https://app.test/welcome#token=abc" });
    render(<InvitesPage />);
    await fillAndCreate();
    expect(h.createInvite).toHaveBeenCalledWith("Ravi", "ravi@x.in");
    const field = (await screen.findByLabelText("Invite link")) as HTMLInputElement;
    expect(field.value).toBe("https://app.test/welcome#token=abc");
    expect(field.readOnly).toBe(true);
    expect(
      screen.getByText("Send this link yourself. It works once and expires in 24 hours."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith("https://app.test/welcome#token=abc");
  });

  it("shows a 409 detail inline", async () => {
    h.createInvite.mockRejectedValue(new ApiError(409, "An invite for this email is already pending"));
    render(<InvitesPage />);
    await fillAndCreate();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "An invite for this email is already pending",
    );
  });

  it("shows an Expired badge on an expired invite", async () => {
    h.invites.mockResolvedValue([{ ...INV, expired: true }]);
    render(<InvitesPage />);
    expect(await screen.findByText("Expired")).toBeInTheDocument();
    expect(screen.getByText(/2 Dec, 10:30 IST/)).toBeInTheDocument();
  });

  it("asks before revoking", async () => {
    h.invites.mockResolvedValue([INV]);
    h.revokeInvite.mockResolvedValue({ ...INV, revoked: true });
    render(<InvitesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    expect(h.revokeInvite).not.toHaveBeenCalled();
    expect(screen.getByText(/Revoke the invite for ravi@x.in\?/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(h.revokeInvite).toHaveBeenCalledWith("i1"));
    await waitFor(() => expect(h.invites).toHaveBeenCalledTimes(2));
  });

  it("New link shows a fresh link", async () => {
    h.invites.mockResolvedValue([INV]);
    h.freshLink.mockResolvedValue({ link: "https://app.test/welcome#token=new" });
    render(<InvitesPage />);
    await userEvent.click(await screen.findByRole("button", { name: "New link" }));
    expect(((await screen.findByLabelText("Invite link")) as HTMLInputElement).value).toBe(
      "https://app.test/welcome#token=new",
    );
  });
});

describe("invites fixes", () => {
  it("an expired invite has no New link and shows the hint", async () => {
    h.invites.mockResolvedValue([{ ...INV, expired: true }]);
    render(<InvitesPage />);
    expect(await screen.findByText("Revoke, then create a new invite.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New link" })).toBeNull();
  });

  it("revoking the invite just created clears its link", async () => {
    h.createInvite.mockResolvedValue({ invite: INV, link: "https://app.test/welcome#token=abc" });
    h.invites.mockResolvedValue([INV]);
    h.revokeInvite.mockResolvedValue({ ...INV, revoked: true });
    render(<InvitesPage />);
    await fillAndCreate();
    await screen.findByLabelText("Invite link");
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(screen.queryByLabelText("Invite link")).toBeNull());
  });

  it("the Copied note does not survive a new link", async () => {
    h.invites.mockResolvedValue([INV]);
    h.createInvite.mockResolvedValue({ invite: INV, link: "https://app.test/welcome#token=abc" });
    h.freshLink.mockResolvedValue({ link: "https://app.test/welcome#token=new" });
    render(<InvitesPage />);
    await fillAndCreate();
    await userEvent.click(await screen.findByRole("button", { name: "Copy" }));
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "New link" }));
    await waitFor(() => expect(screen.queryByText("Copied.")).toBeNull());
  });
});
