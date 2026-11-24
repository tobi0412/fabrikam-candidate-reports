"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { useAccount } from "../../lib/ui";
import { TemplatesWorkspace } from "./workspace";

export default function TemplatesLayout({ children }: { children: ReactNode }) {
  const account = useAccount();
  return account.role === "Manager" ? (
    <TemplatesWorkspace>{children}</TemplatesWorkspace>
  ) : (
    <section className="surface">
      <h1>Templates</h1>
      <p className="muted">
        A Manager account is required to manage templates.
      </p>
      <Link href="/">Return to positions</Link>
    </section>
  );
}
