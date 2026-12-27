import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AxiosError } from "axios";
import { Auth } from "./Auth";
import { useAuth } from "../store/auth";

const post = vi.hoisted(() => vi.fn());
vi.mock("../api/client", () => ({ api: { post } }));

const email = "practice@example.invalid";
const password = "test-practice-only";
const target = "/trade/ETHUSDT?side=sell#order";

function Destination() {
  const { pathname, search, hash } = useLocation();
  return <output>{pathname + search + hash}</output>;
}

function signup() {
  const view = render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      initialEntries={[{ pathname: "/register", search: "?ref=welcome12345", state: { from: target, email } }]}>
      <Routes>
        <Route path="/register" element={<Auth register key="register" />} />
        <Route path="/login" element={<Auth key="login" />} />
        <Route path="*" element={<Destination />} />
      </Routes>
    </MemoryRouter>
  </QueryClientProvider>);
  fireEvent.change(screen.getByLabelText("密码"), { target: { value: password } });
  fireEvent.click(screen.getByRole("button", { name: "注册" }));
  return view;
}

afterEach(() => {
  cleanup();
  useAuth.getState().logout();
  post.mockReset();
});

describe("registration and automatic sign-in", () => {
  it("resumes at login after confirmed registration without passing the password or losing the intended trade", async () => {
    post.mockResolvedValueOnce({}).mockRejectedValueOnce(new AxiosError("offline"))
      .mockResolvedValueOnce({ data: { access_token: "local-test" } });
    signup();
    expect(await screen.findByText(/账户已创建/)).toBeVisible();
    expect(screen.getByLabelText("邮箱")).toHaveValue(email);
    expect(screen.getByLabelText("密码")).toHaveValue("");
    expect(post.mock.calls[0][1]).toMatchObject({ email, referral_code: "WELCOME12345" });
    fireEvent.change(screen.getByLabelText("密码"), { target: { value: password } });
    fireEvent.click(screen.getByRole("button", { name: "登录" }));
    expect(await screen.findByText(target)).toBeVisible();
    expect(post.mock.calls.map(([path]) => path)).toEqual(["/auth/register", "/auth/login", "/auth/login"]);
  });

  it("does not report a timed-out registration as successful or attempt an automatic login", async () => {
    post.mockRejectedValueOnce(new AxiosError("timeout"));
    signup();
    expect(await screen.findByRole("alert")).toHaveTextContent("注册结果暂时无法确认");
    expect(screen.getByRole("link", { name: "去登录" })).toHaveAttribute("href", "/login");
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("discards a delayed login after the original form is left", async () => {
    let finish!: (response: unknown) => void;
    post.mockResolvedValueOnce({}).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const view = signup();
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    view.unmount();
    expect(post.mock.calls[1][2].signal.aborted).toBe(true);
    finish({ data: { access_token: "obsolete" } });
    await Promise.resolve();
    expect(useAuth.getState().token).toBeNull();
  });
});
