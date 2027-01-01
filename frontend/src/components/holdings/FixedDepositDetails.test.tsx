import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { FixedDepositDetails } from "./FixedDepositDetails";

vi.mock("../../lib/api", () => ({ apiJson: vi.fn(async () => ({ instrument_id: 1 })) }));

type Deposit = components["schemas"]["FixedDepositDto"];

const deposit: Deposit = {
  account_id: 2,
  account_label: "Example Bank",
  reference_masked: null,
  rate_pct: "7",
  maturity_date: "2027-12-31",
  interest_payout: null,
  principal: "50000.00",
  interest_credited: "0.00",
  withdrawals: "0.00",
  balance: "50000.00",
  tracking: "detailed",
};

function openForm(over: Partial<Deposit> = {}) {
  render(
    <FixedDepositDetails
      deposit={{ ...deposit, ...over }}
      instrumentId={1}
      privacy={false}
      canAdd
      onAdd={() => {}}
      onChanged={async () => {}}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit FD details" }));
  return screen.getByRole("combobox", { name: "When bank credits interest" });
}

async function savedPayout() {
  fireEvent.click(screen.getByRole("button", { name: "Save FD details" }));
  await waitFor(() => expect(apiJson).toHaveBeenCalled());
  const [, init] = vi.mocked(apiJson).mock.calls[0];
  return JSON.parse(String(init?.body)).interest_payout;
}

afterEach(() => vi.mocked(apiJson).mockClear());

describe("FixedDepositDetails interest payout", () => {
  it("saves At maturity", async () => {
    const select = openForm();
    expect(select).toHaveProperty("value", "");
    fireEvent.change(select, { target: { value: "at_maturity" } });
    expect(await savedPayout()).toBe("at_maturity");
  });

  it("starts from the saved choice and can clear it", async () => {
    const select = openForm({ interest_payout: "at_maturity" });
    expect(select).toHaveProperty("value", "at_maturity");
    fireEvent.change(select, { target: { value: "" } });
    expect(await savedPayout()).toBeNull();
  });

  it.each(["monthly", "quarterly"])(
    "saves %s credits without a maturity date",
    async (value) => {
      const select = openForm({ maturity_date: null });
      expect(select.querySelector(`option[value="${value}"]`)).toBeTruthy();
      fireEvent.change(select, { target: { value } });
      expect(await savedPayout()).toBe(value);
    },
  );

  it("leaves an untouched choice out, so a later maturity date can count as a renewal", async () => {
    openForm({ interest_payout: "at_maturity" });
    fireEvent.change(screen.getByLabelText("Maturity (optional)"), { target: { value: "2030-12-31" } });
    expect(await savedPayout()).toBeUndefined();
  });

  it("is not offered for a bank snapshot", () => {
    render(
      <FixedDepositDetails
        deposit={{ ...deposit, tracking: "summary" }}
        instrumentId={1}
        privacy={false}
        canAdd
        onAdd={() => {}}
        onChanged={async () => {}}
      />,
    );
    expect(screen.queryByText("When bank credits interest")).toBeNull();
  });
});
