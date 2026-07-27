import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, type AuthConfig, type Me } from "./api";

interface AuthState {
  me: Me | null;
  config: AuthConfig | null;
  loading: boolean;
  setMe: (me: Me | null) => void;
  refresh: () => Promise<void>;
  logout: () => Promise<void>;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [loading, setLoading] = useState(true);

  async function refresh() {
    try {
      setMe(await api.me());
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setMe(null);
    }
  }

  useEffect(() => {
    (async () => {
      try {
        setConfig(await api.authConfig());
      } catch {
        /* ignore */
      }
      await refresh();
      setLoading(false);
    })();
  }, []);

  async function logout() {
    try {
      const res = await api.logout();
      setMe(null);
      if (res?.logout_url) {
        window.location.href = res.logout_url;
        return;
      }
    } catch {
      setMe(null);
    }
    // Raw navigation bypasses the router basename, so prefix the deploy base
    // (import.meta.env.BASE_URL ends with "/", e.g. "/whisperx/" or "/").
    window.location.href = `${import.meta.env.BASE_URL}login`;
  }

  return (
    <Ctx.Provider value={{ me, config, loading, setMe, refresh, logout }}>{children}</Ctx.Provider>
  );
}

export function useAuth(): AuthState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside provider");
  return v;
}
