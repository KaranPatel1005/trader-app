import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AmountPicker from "./AmountPicker";

afterEach(cleanup);

const limits = { min: 10000, max: 10000000, presets: [20000] };

describe("AmountPicker", () => {
  it("renders presets from props", async () => {
    const onPick = vi.fn();
    render(<AmountPicker limits={limits} onPick={onPick} />);
    await userEvent.click(screen.getByRole("button", { name: "₹20,000" }));
    expect(onPick).toHaveBeenCalledWith(20000);
  });

  it("refuses a custom amount below the minimum", async () => {
    const onPick = vi.fn();
    render(<AmountPicker limits={limits} onPick={onPick} />);
    await userEvent.type(screen.getByLabelText("Custom amount"), "5000");
    await userEvent.click(screen.getByRole("button", { name: "Use this amount" }));
    expect(screen.getByText("Choose between ₹10,000 and ₹1,00,00,000")).toBeInTheDocument();
    expect(onPick).not.toHaveBeenCalled();
  });

  it("accepts a custom amount in range", async () => {
    const onPick = vi.fn();
    render(<AmountPicker limits={limits} onPick={onPick} />);
    await userEvent.type(screen.getByLabelText("Custom amount"), "250000");
    await userEvent.click(screen.getByRole("button", { name: "Use this amount" }));
    expect(onPick).toHaveBeenCalledWith(250000);
  });

  it("accepts Indian grouping, spaces and a rupee sign ('₹ 1,00,000')", async () => {
    const onPick = vi.fn();
    render(<AmountPicker limits={limits} onPick={onPick} />);
    await userEvent.type(screen.getByLabelText("Custom amount"), "₹ 1,00,000");
    await userEvent.click(screen.getByRole("button", { name: "Use this amount" }));
    expect(onPick).toHaveBeenCalledWith(100000);
  });

  it("refuses anything but whole digits (hex, exponent, decimals)", async () => {
    const onPick = vi.fn();
    render(<AmountPicker limits={limits} onPick={onPick} />);
    for (const text of ["0x186A0", "1e5", "100000.5"]) {
      await userEvent.clear(screen.getByLabelText("Custom amount"));
      await userEvent.type(screen.getByLabelText("Custom amount"), text);
      await userEvent.click(screen.getByRole("button", { name: "Use this amount" }));
      expect(screen.getByRole("alert")).toBeInTheDocument();
    }
    expect(onPick).not.toHaveBeenCalled();
  });
});
