"use client";

import { Menu, Settings } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";

import { BrandSync } from "@/components/brand/brand-sync";
import { Logo } from "@/components/brand/logo";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { isJobActive } from "@/lib/api/constants";
import { useJobs } from "@/lib/api/hooks";
import { cn } from "@/lib/utils";
import { useWsStatus } from "@/lib/ws";

import { BackendOfflineBanner } from "./backend-offline-banner";

const destinations = [
  ["/projects", "Projects"],
  ["/library", "Library"],
  ["/queue", "Queue"],
  ["/templates", "Templates"],
] as const;

function Connection() {
  const { status, reconnect } = useWsStatus();
  const label = status === "open" ? "Connected" : status === "connecting" ? "Connecting…" : "Backend offline";
  const content = <><span aria-hidden className={cn("size-1.5 rounded-full", status === "open" ? "bg-success" : "bg-warning")} />{label}</>;
  const style = "inline-flex items-center gap-2 text-xs font-medium text-muted-foreground";
  return status === "reconnecting"
    ? <button className={style} onClick={reconnect} title="Reconnect to the local backend">{content}</button>
    : <span className={style} title="Local backend">{content}</span>;
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const jobs = useJobs({ limit: 100 });
  const active = jobs.data?.filter((job) => isJobActive(job.status)).length ?? 0;
  const attention = jobs.data?.filter((job) => job.status === "needs_attention").length ?? 0;
  const editor = /^\/projects\/[^/]+\/clips\/[^/]+\/?$/.test(pathname);
  const links = destinations.map(([href, label]) => {
    const current = pathname === href || pathname.startsWith(href + "/");
    return (
      <Link key={href} href={href} aria-current={current ? "page" : undefined} onClick={() => setOpen(false)}
        className={cn("flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition-colors hover:bg-muted hover:text-foreground",
          current ? "bg-muted text-foreground" : "text-muted-foreground")}>
        {label}
        {href === "/queue" && (active > 0 || attention > 0) ? (
          <span className="rounded-full bg-card px-1.5 text-xs tabular-nums" aria-label={`${active} active, ${attention} need attention`}>{active || attention}</span>
        ) : null}
      </Link>
    );
  });
  return (
    <div data-editor-shell={editor || undefined} className="min-h-svh bg-background text-foreground">
      <BrandSync />
      <a href="#main" className="sr-only z-50 rounded-lg bg-card p-3 focus:not-sr-only focus:fixed">Skip to content</a>
      <header className="sticky top-0 z-30 border-b border-border bg-card">
        <div className="mx-auto flex h-[calc(var(--nav-height)-1px)] max-w-[1320px] items-center justify-between gap-3 px-5 md:grid md:grid-cols-[1fr_auto_1fr] md:px-10">
          <Link href="/" aria-label="Clipper home" className="w-fit rounded-lg"><Logo /></Link>
          <nav aria-label="Main" className="hidden items-center gap-1 md:flex">{links}</nav>
          <div className="flex items-center justify-end gap-3 md:gap-5">
            <Connection />
            <Link href="/settings" aria-label="Settings" aria-current={pathname === "/settings" ? "page" : undefined}
              className="hidden size-9 items-center justify-center rounded-lg border border-border hover:bg-muted aria-[current=page]:bg-muted md:flex" title="Settings">
              <Settings className="size-4" aria-hidden />
            </Link>
            <Sheet open={open} onOpenChange={setOpen}>
              <SheetTrigger asChild><Button variant="outline" size="icon" aria-label="Open navigation" className="md:hidden"><Menu /></Button></SheetTrigger>
              <SheetContent side="right" className="w-64 bg-card p-5">
                <SheetTitle>Navigation</SheetTitle>
                <SheetDescription className="sr-only">Clipper workspace</SheetDescription>
                <nav aria-label="Mobile navigation" className="grid gap-1">
                  <Link href="/" className="rounded-lg px-3.5 py-2 text-sm font-medium hover:bg-muted" onClick={() => setOpen(false)}>Home</Link>
                  {links}
                  <Link href="/settings" className="mt-2 border-t border-border px-3.5 py-3 text-sm font-medium" onClick={() => setOpen(false)}>Settings</Link>
                </nav>
              </SheetContent>
            </Sheet>
          </div>
        </div>
      </header>
      <BackendOfflineBanner />
      <main id="main" tabIndex={-1} className="min-w-0 outline-none">{children}</main>
    </div>
  );
}
