import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError, tokenStore, type LoginResponse, type Me } from "./api";

interface AuthState {
  me: Me | null;
  loading: boolean;
  error: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthState | null>(null);
/** Set at sign-in and cleared by the Inbox provider after it has announced the unread count. */
export const ANNOUNCE_INBOX_KEY = "peopleos.announce_inbox";

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(tokenStore.get()));
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!tokenStore.get()) return;
    api<Me>("/api/auth/me")
      .then(setMe)
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.isAuth) tokenStore.clear();
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => setLoading(false));
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    setError(null);
    setLoading(true);
    try {
      const res = await api<LoginResponse>("/api/auth/login", { body: { email, password, channel: "web" } });
      tokenStore.set(res.token);
      sessionStorage.setItem(ANNOUNCE_INBOX_KEY, "1"); // the shell shows "You have N unread items" once
      setMe(res.principal);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      throw e;
    } finally {
      setLoading(false);
    }
  }, []);

  const logout = useCallback(() => {
    tokenStore.clear();
    setMe(null);
  }, []);

  const value = useMemo(() => ({ me, loading, error, login, logout }), [me, loading, error, login, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
