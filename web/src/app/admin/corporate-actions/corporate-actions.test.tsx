import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({ corporateAction: vi.fn() }));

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
import CorporateActionsPage from "./page";

beforeEach(() => {
  h.corporateAction.mockReset();
  h.corporateAction.mockResolvedValue({ action: {}, holdings_changed: 12 });
});

async function fill(kind: "split" | "bonus", a: string, b: string) {
  render(<CorporateActionsPage />);
  await userEvent.type(screen.getByLabelText("Symbol"), "tcs");
  await userEvent.selectOptions(screen.getByLabelText("Kind"), kind);
  if (kind === "split") {
    await userEvent.type(screen.getByLabelText("Shares before"), a);
    await userEvent.type(screen.getByLabelText("Shares after"), b);
  } else {
    await userEvent.type(screen.getByLabelText("Bonus shares"), a);
    await userEvent.type(screen.getByLabelText("Shares held"), b);
  }
  await userEvent.type(screen.getByLabelText("Ex-date"), "2026-12-10");
  await userEvent.click(screen.getByRole("button", { name: "Review" }));
}

describe("corporate actions", () => {
  it("split 1 to 2 sends num=after, den=before and says what happens", async () => {
    await fill("split", "1", "2");
    expect(screen.getByText(/Every 1 share becomes 2/)).toBeInTheDocument();
    expect(screen.getByText(/price is divided by 2/)).toBeInTheDocument();
    expect(h.corporateAction).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() =>
      expect(h.corporateAction).toHaveBeenCalledWith({
        symbol: "TCS",
        kind: "split",
        ratio_num: 2,
        ratio_den: 1,
        ex_date: "2026-12-10",
      }),
    );
    expect(await screen.findByText("Applied. 12 holdings changed.")).toBeInTheDocument();
  });

  it("bonus 1 for 1 sends 2:1", async () => {
    await fill("bonus", "1", "1");
    expect(screen.getByText(/holdings become 2 for every 1/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() =>
      expect(h.corporateAction).toHaveBeenCalledWith(
        expect.objectContaining({ kind: "bonus", ratio_num: 2, ratio_den: 1 }),
      ),
    );
  });

  it("bonus 1 for 2 sends 3:2 and shows the price as a fraction", async () => {
    await fill("bonus", "1", "2");
    expect(screen.getByText(/price is multiplied by 2\/3/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() =>
      expect(h.corporateAction).toHaveBeenCalledWith(
        expect.objectContaining({ ratio_num: 3, ratio_den: 2 }),
      ),
    );
  });

  it("a split with equal counts shows an inline error and no API call", async () => {
    await fill("split", "2", "2");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(h.corporateAction).not.toHaveBeenCalled();
  });

  it("shows the refusal detail as given", async () => {
    h.corporateAction.mockRejectedValue(new ApiError(409, "Apply this on the evening before the ex-date"));
    await fill("split", "1", "2");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Apply this on the evening before the ex-date",
    );
  });

  it("offline on Confirm leaves no Confirm button and says it may already have gone through", async () => {
    h.corporateAction.mockRejectedValue(new ApiError(0, "Practice exchange offline. Lessons still work."));
    await fill("split", "1", "2");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This may already have been applied. Check the Audit page before trying again.",
    );
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  });

  it("an unexpected error is treated the same way", async () => {
    h.corporateAction.mockRejectedValue(new TypeError("body cut short"));
    await fill("split", "1", "2");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This may already have been applied. Check the Audit page before trying again.",
    );
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  });

  it("clears the form after success, so Review cannot resend the same action", async () => {
    await fill("split", "1", "2");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Applied. 12 holdings changed.");
    expect(screen.getByLabelText("Symbol")).toHaveValue("");
    expect(screen.getByLabelText("Shares before")).toHaveValue("");
    expect(screen.getByLabelText("Shares after")).toHaveValue("");
    expect(screen.getByLabelText("Ex-date")).toHaveValue("");
  });
});
