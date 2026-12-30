import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import { connection } from "next/server";
import type { ReactNode } from "react";
import { Shell } from "@/components/shell";
import { currentMode } from "@/lib/session";
import "./globals.css";

const figtree = localFont({ src: "./fonts/figtree.woff2", weight: "300 900", variable: "--font-figtree" });

export const metadata: Metadata = {
  title: "Praxis",
  description: "Governed agent workflows from process documents",
};
export const viewport: Viewport = { themeColor: "#0c1b20" };

export default async function RootLayout({ children }: { children: ReactNode }) {
  await connection(); // every page gets its own script nonce, see proxy.ts
  return (
    <html lang="en" className={figtree.variable}>
      <body>
        <Shell mode={await currentMode()}>{children}</Shell>
      </body>
    </html>
  );
}
