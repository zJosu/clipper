import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";

import { AppShell } from "@/components/layout/app-shell";
import { Providers } from "@/components/providers";
import { PREFERENCES_SCRIPT } from "@/lib/preferences-script";

import "./globals.css";

const sans = localFont({
  src: "./fonts/DM-Sans.ttf",
  variable: "--font-dm-sans",
  weight: "100 1000",
  display: "swap",
});

export const metadata: Metadata = {
  title: {
    default: "Clipper",
    template: "%s · Clipper",
  },
  description: "Turn long horizontal videos into vertical short clips — locally, on your Mac.",
};

export const viewport: Viewport = {
  colorScheme: "light dark",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      // Defaults; the inline script below swaps them from localStorage before first paint.
      className={`${sans.variable} light h-full`}
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: PREFERENCES_SCRIPT }} />
      </head>
      <body className="min-h-full">
        <Providers>
          <AppShell>{children}</AppShell>
        </Providers>
      </body>
    </html>
  );
}
