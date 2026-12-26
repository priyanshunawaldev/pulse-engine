import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ProtectedRoute } from "../components/ProtectedRoute";

const mockUseAuth = vi.fn();

vi.mock("@clerk/react", () => ({
  useAuth: () => mockUseAuth(),
}));

function renderProtected() {
  return render(
    <MemoryRouter initialEntries={["/app/accounts"]}>
      <Routes>
        <Route path="/sign-in" element={<div data-testid="sign-in-page">Sign In</div>} />
        <Route
          path="/app/accounts"
          element={
            <ProtectedRoute>
              <div data-testid="protected-content">Console Content</div>
            </ProtectedRoute>
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

describe("ProtectedRoute", () => {
  it("renders loading state while Clerk isLoaded is false (no redirect or flash)", () => {
    mockUseAuth.mockReturnValue({ isLoaded: false, isSignedIn: false });
    renderProtected();
    expect(screen.getByTestId("auth-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("sign-in-page")).not.toBeInTheDocument();
    expect(screen.queryByTestId("protected-content")).not.toBeInTheDocument();
  });

  it("redirects to /sign-in when loaded and unauthenticated", () => {
    mockUseAuth.mockReturnValue({ isLoaded: true, isSignedIn: false });
    renderProtected();
    expect(screen.getByTestId("sign-in-page")).toBeInTheDocument();
    expect(screen.queryByTestId("protected-content")).not.toBeInTheDocument();
  });

  it("renders children when loaded and authenticated", () => {
    mockUseAuth.mockReturnValue({ isLoaded: true, isSignedIn: true });
    renderProtected();
    expect(screen.getByTestId("protected-content")).toBeInTheDocument();
    expect(screen.queryByTestId("sign-in-page")).not.toBeInTheDocument();
  });
});
