import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "../test/server";
import { renderWithProviders } from "../test/render";
import { LoginPage } from "./LoginPage";
import { SYNTHETIC_ME } from "../test/handlers";

describe("LoginPage", () => {
  it("a successful login navigates to /cases (FR-32)", async () => {
    renderWithProviders(<LoginPage />, { route: "/login", path: "/login" });
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Username"), SYNTHETIC_ME.username);
    await user.type(screen.getByLabelText("Password"), "correct-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    // There's no /cases route mounted in this test, so a successful navigate away
    // from /login is observed as the login form disappearing.
    await waitFor(() => expect(screen.queryByRole("button", { name: "Sign in" })).not.toBeInTheDocument());
  });

  it("shows the server's generic 401 message on a bad password (SEC-18)", async () => {
    renderWithProviders(<LoginPage />, { route: "/login", path: "/login" });
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Username"), SYNTHETIC_ME.username);
    await user.type(screen.getByLabelText("Password"), "wrong-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("invalid username or password");
  });

  it("shows the server's 429 lockout message verbatim (SEC-19)", async () => {
    server.use(
      http.post("/api/auth/login", () =>
        HttpResponse.json({ detail: "too many failed attempts; try again later" }, { status: 429 }),
      ),
    );
    renderWithProviders(<LoginPage />, { route: "/login", path: "/login" });
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Username"), SYNTHETIC_ME.username);
    await user.type(screen.getByLabelText("Password"), "correct-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("too many failed attempts");
  });
});
