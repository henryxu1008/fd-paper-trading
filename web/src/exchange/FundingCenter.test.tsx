import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import FundingCenter from "./FundingCenter";
import { LanguageSelect } from "./LanguageSelect";
import { useLanguage } from "./language";

const customer = vi.hoisted(() => ({ id: "customer", is_admin: false }));
vi.mock("./Wallet", () => ({
  Protected: ({ children }: { children: (wallet: { user: { id: string; is_admin: boolean } }) => ReactNode }) =>
    children({ user: customer }),
}));
vi.mock("../api/client", () => ({
  api: { get: vi.fn(async () => ({ data: { status: "not_requested", revision: 0, intake_available: true } })) },
}));

afterEach(() => {
  cleanup();
  customer.is_admin = false;
  useLanguage.getState().set("zh");
  useLanguage.persist.clearStorage();
});

function openFunding() {
  const cache = new QueryClient();
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/funding?service=identity&lang=pt-BR"]}
      future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <LanguageSelect />
      <FundingCenter />
    </MemoryRouter>
  </QueryClientProvider>);
}

it("lets the site language drive verification even on old funding links", async () => {
  openFunding();
  expect(await screen.findByLabelText("真实姓名")).toBeRequired();
  expect(screen.queryByRole("link", { name: "Português (Brasil)" })).toBeNull();
  expect(screen.getByRole("link", { name: /充值/ })).toHaveAttribute("href", "/funding?service=deposit");

  fireEvent.change(screen.getByRole("combobox", { name: "Language" }), { target: { value: "es" } });
  expect(screen.getByRole("heading", { name: "Centro de fondos" })).toBeVisible();
  fireEvent.change(screen.getByLabelText("Tipo de documento"), { target: { value: "passport" } });
  expect(screen.getByLabelText("Página de datos del pasaporte")).toBeRequired();
  expect(screen.queryByLabelText("Reverso del documento")).toBeNull();

  fireEvent.change(screen.getByRole("combobox", { name: "Language" }), { target: { value: "pt-BR" } });
  expect(screen.getByRole("heading", { name: "Central de fundos" })).toBeVisible();
  fireEvent.change(screen.getByLabelText("Tipo de documento"), { target: { value: "driver_license" } });
  expect(screen.getByLabelText("Verso do documento")).toBeRequired();
  expect(screen.getByLabelText("Selfie segurando o documento (opcional)")).not.toBeRequired();
});

it("explains the missing submission form to administrators and links to their review queue", async () => {
  customer.is_admin = true;
  openFunding();
  expect(await screen.findByText(/当前登录的是管理员账户/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "提交认证" })).toBeNull();
  expect(screen.getByRole("link", { name: "实名认证审核" })).toHaveAttribute("href", "/admin/identity-reviews");
});
