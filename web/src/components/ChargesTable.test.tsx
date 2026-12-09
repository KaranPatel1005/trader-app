import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import ChargesTable from "./ChargesTable";
import { inr } from "@/lib/format";

afterEach(cleanup);

const buy = { brokerage: 1.5, stt: 0.25, exchange_txn: 0.1, sebi: 0.01, stamp: 0.03, gst: 0.29, total: 2.18 };
const sell = { brokerage: 1.5, stt: 0.5, exchange_txn: 0.1, sebi: 0.01, gst: 0.29, total: 2.4 };

describe("ChargesTable", () => {
  it("shows the label, every key of both legs and the combined total", () => {
    render(<ChargesTable buy={buy} sell={sell} />);
    expect(screen.getByText("Estimated charges")).toBeInTheDocument();
    const rows = screen.getAllByRole("row");
    for (const label of ["Brokerage", "STT", "Exchange", "SEBI", "Stamp", "GST"]) {
      expect(screen.getByRole("row", { name: new RegExp(`^${label}`) })).toBeInTheDocument();
    }
    expect(rows.length).toBeGreaterThan(6);
    const total = screen.getByRole("row", { name: /^Total/ });
    expect(within(total).getByText(inr(2.18))).toBeInTheDocument();
    expect(within(total).getByText(inr(2.4))).toBeInTheDocument();
    expect(within(total).getByText(inr(4.58))).toBeInTheDocument();
  });

  it("renders an unknown key too", () => {
    render(<ChargesTable buy={{ ...buy, mystery_fee: 7 }} sell={sell} />);
    expect(screen.getByRole("row", { name: /^Mystery fee/ })).toBeInTheDocument();
  });
});
