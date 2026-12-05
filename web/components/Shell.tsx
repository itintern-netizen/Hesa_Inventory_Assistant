"use client";
// App frame: Hesa Stock header, sign-in gate, navigation (Chat, My Orders): at the bottom on phones and
// tablets, in the header on laptops and desktops (1024px and up, full width).
import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import type { Me } from "@/lib/types";
import SignIn from "./SignIn";

type Session = { me: Me; signedOut: () => void };
const SessionContext = createContext<Session | null>(null);

export function useSession(): Session {
  const s = useContext(SessionContext);
  if (!s) throw new Error("useSession outside Shell");
  return s;
}

export default function Shell({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const pathname = usePathname();

  const load = useCallback(async () => {
    try {
      const r = await api<Me>("/api/me");
      setMe(r.ok ? r.data : { signed_in: false });
    } catch {
      setMe({ signed_in: false });
    }
  }, []);

  const ownFrame = pathname.startsWith("/manager") || pathname.startsWith("/head-office");
  useEffect(() => {
    if (!ownFrame) load();
  }, [load, ownFrame]);

  const signedOut = useCallback(() => {
    sessionStorage.clear();
    setMe({ signed_in: false });
  }, []);

  async function signOut() {
    await api("/api/logout", { body: {} }).catch(() => undefined);
    signedOut();
  }

  // The manager (/manager) and head office (/head-office) apps have their own sign-in and frame.
  if (ownFrame) return <>{children}</>;

  const tabs = [
    { href: "/", label: "Chat" },
    { href: "/orders", label: "My Orders" },
  ];
  const isActive = (href: string) => (href === "/" ? pathname === "/" : pathname.startsWith(href));

  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-3xl flex-col lg:max-w-none">
      <header className="sticky top-0 z-20 flex items-center justify-between gap-4 border-b-4 border-hesa bg-charcoal px-4 py-3 text-white lg:h-16 lg:px-6 lg:py-0">
        <span className="flex items-center gap-8">
          <span className="text-lg font-bold tracking-tight">Hesa Stock</span>
          {me?.signed_in && (
            <nav className="hidden h-16 items-stretch gap-1 lg:flex" aria-label="Main">
              {tabs.map((t) => (
                <Link
                  key={t.href}
                  href={t.href}
                  aria-current={isActive(t.href) ? "page" : undefined}
                  className={`flex items-center border-b-4 px-3 text-sm font-semibold ${
                    isActive(t.href) ? "border-hesa text-white" : "border-transparent text-neutral-300 hover:text-white"
                  }`}
                >
                  {t.label}
                </Link>
              ))}
            </nav>
          )}
        </span>
        {me?.signed_in && (
          <div className="flex items-center gap-3 text-right text-xs">
            <span className="leading-tight">
              <span className="block font-semibold">{me.name}</span>
              <span className="block text-neutral-300">{me.home}</span>
            </span>
            <button type="button" onClick={signOut} className="min-h-9 rounded-md border border-neutral-500 px-2 text-xs hover:border-white">
              Sign out
            </button>
          </div>
        )}
      </header>

      {me === null ? (
        <p className="p-6 text-sm text-ink-muted">Loading…</p>
      ) : !me.signed_in ? (
        <SignIn onSignedIn={load} />
      ) : (
        <SessionContext.Provider value={{ me, signedOut }}>
          <main className="flex min-w-0 flex-1 flex-col pb-16 lg:pb-0">{children}</main>
          <nav className="fixed inset-x-0 bottom-0 z-20 border-t border-line bg-white lg:hidden" aria-label="Main">
            <div className="mx-auto grid max-w-3xl grid-cols-2">
              {tabs.map((t) => {
                const active = isActive(t.href);
                return (
                  <Link
                    key={t.href}
                    href={t.href}
                    aria-current={active ? "page" : undefined}
                    className={`flex h-14 items-center justify-center border-t-4 text-sm font-semibold ${
                      active ? "border-hesa text-charcoal" : "border-transparent text-ink-muted hover:text-charcoal"
                    }`}
                  >
                    {t.label}
                  </Link>
                );
              })}
            </div>
          </nav>
        </SessionContext.Provider>
      )}
    </div>
  );
}
