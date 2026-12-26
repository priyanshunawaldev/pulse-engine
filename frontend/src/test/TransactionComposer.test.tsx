import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../lib/api";
import { TransactionComposer, TransactionDetailDrawer } from "../pages/TransactionsPage";
import type { Account, Transaction } from "../types/ledger";

const MOCK_ACCOUNTS: Account[] = [
  {
    id: "acc-1111",
    account_number: "ACC-USD-1111",
    owner_name: "Alice Checking",
    currency: "USD",
    initial_balance: "500.0000",
    balance: "500.0000",
    status: "ACTIVE",
    version: 1,
    created_at: "2026-12-24T00:00:00Z",
    updated_at: "2026-12-24T00:00:00Z",
  },
  {
    id: "acc-2222",
    account_number: "ACC-USD-2222",
    owner_name: "Bob Savings",
    currency: "USD",
    initial_balance: "100.0000",
    balance: "100.0000",
    status: "ACTIVE",
    version: 1,
    created_at: "2026-12-24T00:00:00Z",
    updated_at: "2026-12-24T00:00:00Z",
  },
];

const MOCK_TX: Transaction = {
  id: "tx-9999",
  idempotency_key: "tx_init_key",
  description: "Test transfer",
  status: "COMPLETED",
  created_at: "2026-12-24T00:00:00Z",
  entries: [
    {
      id: "e-1",
      transaction_id: "tx-9999",
      account_id: "acc-1111",
      amount: "-25.0000",
      entry_type: "DEBIT",
      running_balance: "475.0000",
      created_at: "2026-12-24T00:00:00Z",
    },
    {
      id: "e-2",
      transaction_id: "tx-9999",
      account_id: "acc-2222",
      amount: "25.0000",
      entry_type: "CREDIT",
      running_balance: "125.0000",
      created_at: "2026-12-24T00:00:00Z",
    },
  ],
};

describe("TransactionComposer", () => {
  it("keeps submit disabled until Net Sum === 0.0000 and replays pinned idempotency key", async () => {
    const onSubmit = vi
      .fn()
      .mockResolvedValueOnce(MOCK_TX)
      .mockResolvedValueOnce(MOCK_TX)
      .mockRejectedValueOnce(new ApiError({ status: 409, message: "IDEMPOTENCY_CONFLICT" }));

    render(
      <TransactionComposer
        accounts={MOCK_ACCOUNTS}
        onSubmitTransaction={onSubmit}
        isPending={false}
      />,
    );

    const submitBtn = screen.getByTestId("submit-transaction");
    expect(submitBtn).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Leg 1 account"), { target: { value: "acc-1111" } });
    fireEvent.change(screen.getByLabelText("Leg 2 account"), { target: { value: "acc-2222" } });
    fireEvent.change(screen.getByLabelText("Leg 1 amount"), { target: { value: "25.0000" } });
    fireEvent.change(screen.getByLabelText("Leg 2 amount"), { target: { value: "20.0000" } });

    expect(screen.getByTestId("net-sum-indicator")).toHaveTextContent("Net Sum: -5.0000");
    expect(submitBtn).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Leg 2 amount"), { target: { value: "25.0000" } });
    expect(screen.getByTestId("net-sum-indicator")).toHaveTextContent("Net Sum: 0.0000");
    expect(submitBtn).not.toBeDisabled();

    // First submit commits
    fireEvent.click(submitBtn);
    await waitFor(() =>
      expect(screen.getByText("200 Transaction Committed")).toBeInTheDocument(),
    );

    // Second submit with same pinned key surfaces 200 cached replay
    fireEvent.click(submitBtn);
    await waitFor(() =>
      expect(screen.getByText("200 Cached Idempotent Replay")).toBeInTheDocument(),
    );

    // Third submit returning 409 surfaces conflict clearly
    fireEvent.click(submitBtn);
    await waitFor(() => expect(screen.getByText("409 Conflict")).toBeInTheDocument());

    expect(onSubmit).toHaveBeenCalledTimes(3);
    const firstKey = onSubmit.mock.calls[0][0].idempotency_key;
    expect(onSubmit.mock.calls[1][0].idempotency_key).toBe(firstKey);
  });
});

describe("TransactionDetailDrawer — 1-click Reversal", () => {
  it("surfaces 422 Insufficient Funds and 409 Already Reversed alerts", async () => {
    const onReverse = vi
      .fn()
      .mockRejectedValueOnce(new ApiError({ status: 422, message: "Insufficient funds" }))
      .mockRejectedValueOnce(new ApiError({ status: 409, message: "Already reversed" }));

    render(
      <TransactionDetailDrawer
        transaction={MOCK_TX}
        onClose={() => {}}
        onReverse={onReverse}
        isReversing={false}
      />,
    );

    const revBtn = screen.getByTestId("reverse-transaction-btn");
    fireEvent.click(revBtn);
    await waitFor(() =>
      expect(screen.getByText("422 Insufficient Funds")).toBeInTheDocument(),
    );

    fireEvent.click(revBtn);
    await waitFor(() =>
      expect(screen.getByText("409 Already Reversed / Conflict")).toBeInTheDocument(),
    );
  });
});
