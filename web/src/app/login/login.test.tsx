import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("reason=Account disabled"),
}));
vi.mock("@/lib/supabase", () => ({
  supabase: { auth: { signInWithPassword: vi.fn() } },
}));

import LoginPage from "./page";

afterEach(cleanup);

describe("login", () => {
  it("shows the reason in an alert", () => {
    render(<LoginPage />);
    expect(screen.getByRole("alert")).toHaveTextContent("Account disabled");
    expect(screen.queryByText(/sign up/i)).toBeNull();
  });
});
