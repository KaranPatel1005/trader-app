import { describe, expect, it } from "vitest";
import { newClientOrderId, toRequest, validate, type FormState } from "./orderForm";

const base: FormState = {
  side: "BUY",
  product: "MIS",
  type: "MARKET",
  qty: "10",
  limit: "",
  trigger: "",
};

describe("validate", () => {
  it("rejects a non-whole or zero quantity", () => {
    expect(validate({ ...base, qty: "1.5" })).toBe("Quantity must be a whole number of at least 1");
    expect(validate({ ...base, qty: "0" })).toBe("Quantity must be a whole number of at least 1");
    expect(validate({ ...base, qty: "" })).toBe("Quantity must be a whole number of at least 1");
  });
  it("accepts a market order", () => {
    expect(validate(base)).toBeNull();
  });
  it("asks for the prices the type needs", () => {
    expect(validate({ ...base, type: "LIMIT" })).toBe("Enter a limit price");
    expect(validate({ ...base, type: "SL", limit: "100" })).toBe("Enter a trigger price");
    expect(validate({ ...base, type: "SL-M" })).toBe("Enter a trigger price");
  });
  it("checks the 0.05 tick", () => {
    expect(validate({ ...base, type: "LIMIT", limit: "100.03" })).toBe(
      "Price must be a multiple of ₹0.05",
    );
    expect(validate({ ...base, type: "LIMIT", limit: "100.051" })).toBe(
      "Price must be a multiple of ₹0.05",
    );
    expect(validate({ ...base, type: "LIMIT", limit: "100.05" })).toBeNull();
    expect(validate({ ...base, type: "LIMIT", limit: "0" })).toBe("Price must be greater than 0");
  });
});

describe("toRequest", () => {
  it("sends no prices for MARKET", () => {
    const r = toRequest({ ...base, limit: "5", trigger: "6" }, "TCS", "id-1");
    expect(r).toEqual({
      client_order_id: "id-1",
      symbol: "TCS",
      side: "BUY",
      product: "MIS",
      type: "MARKET",
      qty: 10,
    });
    expect("limit_price" in r).toBe(false);
    expect("trigger_price" in r).toBe(false);
  });
  it("sends both prices for SL as numbers", () => {
    const r = toRequest({ ...base, type: "SL", limit: "100.05", trigger: "101" }, "TCS", "id-2");
    expect(r.limit_price).toBe(100.05);
    expect(r.trigger_price).toBe(101);
  });
});

describe("newClientOrderId", () => {
  it("matches the backend pattern", () => {
    const id = newClientOrderId();
    expect(id).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(id).toContain("-");
    expect(newClientOrderId()).not.toBe(id);
  });
});
