import type { ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { render } from "@testing-library/react";
import { AuthProvider } from "../auth/AuthProvider";

interface RenderOptions {
  route?: string;
  path?: string;
  withAuth?: boolean;
}

// A fresh QueryClient per render (retries off, so a mocked 401/403/404 resolves
// immediately instead of retrying and timing the test out), inside a MemoryRouter so
// useParams/useLocation/useNavigate all work as in the real app.
export function renderWithProviders(
  ui: ReactElement,
  { route = "/", path = "/", withAuth = true }: RenderOptions = {},
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  const routed = (
    <MemoryRouter initialEntries={[route]}>
      <Routes>
        <Route path={path} element={ui} />
      </Routes>
    </MemoryRouter>
  );

  return render(
    <QueryClientProvider client={queryClient}>
      {withAuth ? <AuthProvider>{routed}</AuthProvider> : routed}
    </QueryClientProvider>,
  );
}
