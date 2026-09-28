import { createContext, useCallback, useContext, useMemo, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch, ApiError } from "../api/client";
import type { MeOut } from "../api/types";

// The CSRF token lives only here, in React (query-cache) state -- never written to
// the browser's persistent or session-scoped key/value storage (SEC-22). A page
// reload loses it and it's re-fetched from GET /auth/me, which the httpOnly session
// cookie still authenticates.
//
// Bug fix (FR-36, SEC-17, DECISIONS #38): the ["me"] query's data type is
// `MeOut | null`, never `undefined`, once a session has existed in this tab. Calling
// `setQueryData(ME_KEY, undefined)` is a no-op in TanStack Query v5 -- it does not
// clear the cached value -- so the mounted `useQuery` observer below kept rendering
// the *previous* user's `MeOut` (and its `csrf_token`) after logout, right up until a
// full page reload rebuilt the QueryClient from scratch. `null` is a real value, so
// setting it here does update the observer and immediately flips `isAuthenticated` to
// false. Logout and login also drop every other cached query (case detail, review
// queue, letter) so no other user's data can be read or acted on under the new
// session.

const ME_KEY = ["me"] as const;

interface AuthContextValue {
  me: MeOut | undefined;
  isLoading: boolean;
  isAuthenticated: boolean;
  login: (username: string, password: string) => Promise<MeOut>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

async function fetchMe(): Promise<MeOut> {
  return apiFetch<MeOut>("/auth/me");
}

function dropEverythingExceptMe(queryClient: ReturnType<typeof useQueryClient>) {
  queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
  queryClient.getMutationCache().clear();
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();

  const query = useQuery({
    queryKey: ME_KEY,
    queryFn: fetchMe,
    retry: false,
    // A 401 here is an expected "not signed in" state, not a transient error --
    // never retried, and its rejection is read via `query.isError` below rather
    // than left to throw during render.
    throwOnError: false,
  });

  const login = useCallback(
    async (username: string, password: string) => {
      await queryClient.cancelQueries({ queryKey: ME_KEY });
      const me = await apiFetch<MeOut>("/auth/login", { method: "POST", body: { username, password } });
      dropEverythingExceptMe(queryClient);
      queryClient.setQueryData(ME_KEY, me);
      return me;
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    const current = queryClient.getQueryData<MeOut | null>(ME_KEY);
    try {
      await apiFetch<void>("/auth/logout", { method: "POST", csrfToken: current?.csrf_token });
    } catch (err) {
      // Logging out is best-effort client-side regardless of the server's answer
      // (e.g. the session had already expired) -- but never swallow an error the
      // caller might want to see (SEC-07 has no bearing here; this is client-only).
      if (!(err instanceof ApiError && err.status === 401)) throw err;
    } finally {
      await queryClient.cancelQueries({ queryKey: ME_KEY });
      queryClient.setQueryData(ME_KEY, null);
      dropEverythingExceptMe(queryClient);
    }
  }, [queryClient]);

  const value = useMemo<AuthContextValue>(
    () => ({
      me: query.data ?? undefined,
      isLoading: query.isLoading,
      isAuthenticated: Boolean(query.data),
      login,
      logout,
    }),
    [query.data, query.isLoading, login, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within an AuthProvider");
  return ctx;
}
