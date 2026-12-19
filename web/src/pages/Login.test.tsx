import { beforeEach, describe, expect, it, vi } from "vitest";
import { Routes, Route } from "react-router-dom";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import Login from "./Login";
import { renderWithProviders } from "../test-utils";
import { useAuth } from "../store/auth";

const mocks = vi.hoisted(() => ({ apiPost: vi.fn() }));

vi.mock("../api/client", () => ({
  api: { post: mocks.apiPost, get: vi.fn(), delete: vi.fn() },
  apiErrorMessage: (e: unknown) => {
    const err = e as { response?: { data?: { error?: { message?: string } } } };
    return err?.response?.data?.error?.message ?? "Request failed";
  },
}));

beforeEach(() => {
  mocks.apiPost.mockReset();
  useAuth.setState({ token: null });
});

function renderLogin() {
  return renderWithProviders(
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/" element={<div>home</div>} />
    </Routes>,
    { route: "/login" }
  );
}

describe("Login", () => {
  it("waits for a second factor and retains the login destination", async () => {
    mocks.apiPost.mockRejectedValueOnce({ response: { data: { error: { code: "factor_required" } } } })
      .mockResolvedValueOnce({ data: { access_token: "second-factor-session" } });
    renderLogin();
    fireEvent.change(screen.getByLabelText(/Email/i), { target: { value: "mfa@example.com" } });
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: "password" } });
    fireEvent.click(screen.getByRole("button", { name: /Log in/i }));
    const factor = await screen.findByLabelText("Authenticator or backup code");
    expect(useAuth.getState().token).toBeNull();
    fireEvent.change(factor, { target: { value: "012345" } });
    fireEvent.click(screen.getByRole("button", { name: /Log in/i }));
    expect(await screen.findByText("home")).toBeInTheDocument();
    expect(mocks.apiPost).toHaveBeenLastCalledWith("/auth/login",
      { email: "mfa@example.com", password: "password", factor: "012345" });
    expect(useAuth.getState().token).toBe("second-factor-session");
  });

  it("displays the API error and stays on the page on invalid credentials", async () => {
    mocks.apiPost.mockRejectedValue({
      response: { status: 401, data: { error: { message: "Invalid credentials" } } },
    });
    renderLogin();

    fireEvent.change(screen.getByLabelText(/Email/i), { target: { value: "u@e.com" } });
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: /Log in/i }));

    await waitFor(() =>
      expect(screen.getByText("Invalid credentials")).toBeInTheDocument()
    );
    expect(screen.queryByText("home")).not.toBeInTheDocument();
    expect(useAuth.getState().token).toBeNull();
  });

  it("logs in and navigates on success", async () => {
    mocks.apiPost.mockResolvedValue({
      data: { access_token: "tok", expires_in: 3600, user_id: "u1" },
    });
    renderLogin();

    fireEvent.change(screen.getByLabelText(/Email/i), { target: { value: "u@e.com" } });
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: "password" } });
    fireEvent.click(screen.getByRole("button", { name: /Log in/i }));

    await waitFor(() => expect(screen.getByText("home")).toBeInTheDocument());
    expect(useAuth.getState().token).toBe("tok");
  });
});
