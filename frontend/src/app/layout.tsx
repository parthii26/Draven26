import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { inter, manrope } from "@/fonts";
import "./globals.css";

export const metadata: Metadata = {
  title: "Draven — HR Recruitment",
  description:
    "Draven HR candidate management and simulated AI screening. Local development build; no real calls are placed.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${manrope.variable}`}>
      <body>
        <a className="skip-link" href="#main-content">
          Skip to main content
        </a>
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
