import { describe, expect, it } from "vitest";
import { screen } from "@testing-library/react";
import { render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { server } from "../test/server";
import { AuthProvider } from "./AuthProvider";
import { RequireAuth } from "./RequireAuth";

function renderAtCases() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <MemoryRouter initialEntries={["/cases"]}>
          <Routes>
            <Route path="/login" element={<p>Login page</p>} />
            <Route
              path="/cases"
              element={
                <RequireAuth>
                  <p>Protected content</p>
                </RequireAuth>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

describe("RequireAuth", () => {
  it("redirects an unauthenticated visitor away from a protected route to /login", async () => {
    server.use(
      http.get("/api/auth/me", () => HttpResponse.json({ detail: "invalid or missing session" }, { status: 401 })),
    );

    renderAtCases();

    expect(await screen.findByText("Login page")).toBeInTheDocument();
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
  });

  it("renders the protected content once /auth/me resolves", async () => {
    renderAtCases();

    expect(await screen.findByText("Protected content")).toBeInTheDocument();
  });
});
