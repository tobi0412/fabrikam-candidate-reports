"use client";

import { useRef, useState } from "react";

export function useSubmit() {
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const keys = useRef(new Map<string, string>());

  function reset(id: string) {
    keys.current.delete(id);
  }

  async function run(action: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      await action();
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function key(id: string) {
    let current = keys.current.get(id);
    if (!current) {
      current = crypto.randomUUID();
      keys.current.set(id, current);
    }
    return current;
  }

  return { busy, run, key, reset };
}
