"use client";
// Phone + PIN sign-in. Field officers use FastAPI /api/login; managers /api/manager/login.
import { useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { Button, Note, Panel } from "./ui";

export default function SignIn({
  onSignedIn,
  endpoint = "/api/login",
  hint = "Field officers: your phone number and PIN.",
}: {
  onSignedIn: () => void;
  endpoint?: string;
  hint?: string;
}) {
  const [phone, setPhone] = useState("");
  const [pin, setPin] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api<{ ok: boolean; message: string }>(endpoint, { body: { phone, pin } });
      if (r.ok) {
        sessionStorage.clear();
        onSignedIn();
      } else {
        setError(r.data.message);
      }
    } catch {
      setError("The server could not be reached. Is the FastAPI app running?");
    } finally {
      setBusy(false);
      setPin("");
    }
  }

  return (
    <div className="flex flex-1 items-start justify-center px-4 py-10">
      <Panel className="w-full max-w-sm p-5">
        <h1 className="text-xl font-bold">Sign in</h1>
        <p className="mt-1 text-sm text-ink-muted">{hint}</p>
        <form onSubmit={submit} className="mt-5 flex flex-col gap-4">
          <label className="flex flex-col gap-1 text-sm font-semibold">
            Phone number
            <input
              className="min-h-11 rounded-md border border-neutral-400 px-3 text-base font-normal"
              inputMode="tel"
              autoComplete="tel"
              maxLength={20}
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              required
            />
          </label>
          <label className="flex flex-col gap-1 text-sm font-semibold">
            PIN
            <input
              className="min-h-11 rounded-md border border-neutral-400 px-3 text-base font-normal tracking-widest"
              type="password"
              inputMode="numeric"
              autoComplete="current-password"
              pattern="[0-9]{4,8}"
              maxLength={8}
              value={pin}
              onChange={(e) => setPin(e.target.value)}
              required
            />
          </label>
          {error && <Note tone="error">{error}</Note>}
          <Button type="submit" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>
        </form>
      </Panel>
    </div>
  );
}
