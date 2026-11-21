import type { Metadata } from "next";
import type { ReactNode } from "react";
import { AuthMode } from "../lib/ui";
import "./portal.css";

export const dynamic = "force-dynamic";

export const metadata: Metadata = { title: "Fabrikam | Candidate Reports" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AuthMode entra={process.env.PORTAL_AUTH_MODE === "entra"}>
          {children}
        </AuthMode>
      </body>
    </html>
  );
}
