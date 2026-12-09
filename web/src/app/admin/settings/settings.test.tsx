import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

afterEach(cleanup);

const h = vi.hoisted(() => ({ settings: vi.fn(), putSetting: vi.fn() }));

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
import SettingsPage from "./page";

const SETTINGS = {
  universe: ["TCS", "INFY"],
  wallet_limits: { min: 10000, max: 10000000, presets: [50000, 100000] },
  charges: {
    intraday: {
      brokerage_pct: 0.03,
      brokerage_cap_inr: 20,
      stt_buy_pct: 0,
      stt_sell_pct: 0.025,
      exchange_txn_pct: 0.00297,
      sebi_per_crore_inr: 10,
      stamp_buy_pct: 0.003,
      gst_pct: 18,
    },
    delivery: {
      brokerage_pct: 0,
      brokerage_cap_inr: 0,
      stt_buy_pct: 0.1,
      stt_sell_pct: 0.1,
      exchange_txn_pct: 0.00297,
      sebi_per_crore_inr: 10,
      stamp_buy_pct: 0.015,
      gst_pct: 18,
    },
  },
  mis_times: { entry_cutoff: "15:00", squareoff: "15:10" },
  feed_enabled: true,
  invite_days: 7,
};

beforeEach(() => {
  Object.values(h).forEach((f) => f.mockReset());
  h.settings.mockResolvedValue(SETTINGS);
});

describe("settings page", () => {
  it("shows one card per key except feed_enabled", async () => {
    render(<SettingsPage />);
    expect(await screen.findByRole("region", { name: "Universe" })).toBeInTheDocument();
    for (const n of ["Wallet limits", "Charges", "Intraday times", "Invite days"]) {
      expect(screen.getByRole("region", { name: n })).toBeInTheDocument();
    }
    expect(screen.queryByText(/feed_enabled/)).toBeNull();
    expect(screen.getByText("Estimated rates")).toBeInTheDocument();
  });

  it("sends the universe lines as typed", async () => {
    h.putSetting.mockResolvedValue({ key: "universe", value: ["TCS", "INFY"] });
    render(<SettingsPage />);
    const card = await screen.findByRole("region", { name: "Universe" });
    const box = within(card).getByRole("textbox");
    await userEvent.clear(box);
    await userEvent.type(box, "tcs{Enter}INFY");
    await userEvent.click(within(card).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.putSetting).toHaveBeenCalledWith("universe", ["tcs", "INFY"]));
  });

  it("shows a 422 detail as given", async () => {
    h.putSetting.mockRejectedValue(new ApiError(422, "Universe has duplicate symbols"));
    render(<SettingsPage />);
    const card = await screen.findByRole("region", { name: "Universe" });
    await userEvent.click(within(card).getByRole("button", { name: "Save" }));
    expect(await within(card).findByRole("alert")).toHaveTextContent(
      "Universe has duplicate symbols",
    );
  });

  it("sends wallet limits as numbers and presets as a number array", async () => {
    h.putSetting.mockResolvedValue({ key: "wallet_limits", value: {} });
    render(<SettingsPage />);
    const card = await screen.findByRole("region", { name: "Wallet limits" });
    const presets = within(card).getByLabelText("Presets");
    await userEvent.clear(presets);
    await userEvent.type(presets, "50000, 100000,500000");
    await userEvent.click(within(card).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(h.putSetting).toHaveBeenCalledWith("wallet_limits", {
        min: 10000,
        max: 10000000,
        presets: [50000, 100000, 500000],
      }),
    );
  });

  it("rejects a non-number preset without calling the API", async () => {
    render(<SettingsPage />);
    const card = await screen.findByRole("region", { name: "Wallet limits" });
    const presets = within(card).getByLabelText("Presets");
    await userEvent.clear(presets);
    await userEvent.type(presets, "50000, abc");
    await userEvent.click(within(card).getByRole("button", { name: "Save" }));
    expect(await within(card).findByRole("alert")).toBeInTheDocument();
    expect(h.putSetting).not.toHaveBeenCalled();
  });

  it("sends times as HH:MM strings and invite days as a number", async () => {
    h.putSetting.mockResolvedValue({ key: "x", value: null });
    render(<SettingsPage />);
    const times = await screen.findByRole("region", { name: "Intraday times" });
    await userEvent.click(within(times).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(h.putSetting).toHaveBeenCalledWith("mis_times", {
        entry_cutoff: "15:00",
        squareoff: "15:10",
      }),
    );
    const days = screen.getByRole("region", { name: "Invite days" });
    await userEvent.click(within(days).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.putSetting).toHaveBeenCalledWith("invite_days", 7));
  });
});
