import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OneTimeSecretBanner } from "../pages/WebhooksPage";

describe("OneTimeSecretBanner", () => {
  it("displays the returned whsec_ secret once and invokes onDismiss", () => {
    const onDismiss = vi.fn();
    render(
      <OneTimeSecretBanner
        secret="whsec_abcdef1234567890"
        targetUrl="https://hooks.example.com/ledger"
        onDismiss={onDismiss}
      />,
    );

    expect(screen.getByTestId("one-time-secret-banner")).toBeInTheDocument();
    expect(screen.getByText("whsec_abcdef1234567890")).toBeInTheDocument();
    expect(screen.getByText(/hooks\.example\.com\/ledger/)).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Dismiss message"));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});
