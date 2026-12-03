import React, { createContext, useContext, useEffect, useState, useCallback } from 'react';
import { api, getToken, saveToken, clearToken } from '@/src/lib/api';
import { loadLiveRates } from '@/src/lib/currency';

export type User = {
  user_id: string;
  email: string;
  name: string;
  picture?: string | null;
  provider?: string;
  primary_currency?: string;
  background_image?: string | null;
  blocked_users?: string[];
  subscription?: { active: boolean; plan?: string | null; renews_at?: string | null };
};

type AuthCtx = {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (name: string, email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  loginWithGoogle: (idToken: string) => Promise<void>;
  refresh: () => Promise<void>;
  setSession: (token: string, user: User) => Promise<void>;
  clearSession: () => Promise<void>;
};

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const token = await getToken();
      if (!token) { setUser(null); return; }
      const me = await api('/me');
      setUser(me);
    } catch {
      await clearToken();
      setUser(null);
    }
  }, []);

  useEffect(() => {
    (async () => {
      loadLiveRates(() => api('/fx/rates'));
      await refresh();
      setLoading(false);
    })();
  }, [refresh]);

  const login = async (email: string, password: string) => {
    const r = await api('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) });
    await saveToken(r.token);
    setUser(r.user);
  };

  const register = async (name: string, email: string, password: string) => {
    const r = await api('/auth/register', { method: 'POST', body: JSON.stringify({ email, password, name }) });
    await saveToken(r.token);
    setUser(r.user);
  };

  const logout = async () => {
    try { await api('/auth/logout', { method: 'POST' }); } catch {}
    await clearToken();
    setUser(null);
  };

  const loginWithGoogle = async (idToken: string) => {
    const r = await api('/auth/google', { method: 'POST', body: JSON.stringify({ id_token: idToken }) });
    await saveToken(r.token);
    setUser(r.user);
  };

  /** Store a token + user returned by the API (password reset / change). */
  const setSession = async (token: string, u: User) => {
    await saveToken(token);
    setUser(u);
  };

  /** Forget the session locally without calling the API (e.g. after account deletion). */
  const clearSession = async () => {
    await clearToken();
    setUser(null);
  };

  return (
    <Ctx.Provider value={{ user, loading, login, register, logout, loginWithGoogle, refresh, setSession, clearSession }}>
      {children}
    </Ctx.Provider>
  );
}

export function useAuth() {
  const c = useContext(Ctx);
  if (!c) throw new Error('AuthProvider missing');
  return c;
}
