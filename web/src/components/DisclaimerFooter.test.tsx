import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import DisclaimerFooter from "./DisclaimerFooter";

describe("DisclaimerFooter", () => {
  it("shows the disclaimer line", () => {
    render(<DisclaimerFooter />);
    expect(
      screen.getByText("Practice money · education only · not advice"),
    ).toBeInTheDocument();
  });
});
