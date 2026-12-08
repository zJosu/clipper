"use client";

import {
  Clapperboard,
  FolderKanban,
  LayoutDashboard,
  ListVideo,
  Menu,
  Palette,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  Sun,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type MouseEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { API_BASE_URL } from "@/lib/api/client";
import { isJobActive } from "@/lib/api/constants";
import { useJobs } from "@/lib/api/hooks";
import { NEW_PROJECT_HREF, requestNewProjectFocus } from "@/lib/new-project";
import { useSidebarCollapsed, useTheme } from "@/lib/preferences";
import { cn } from "@/lib/utils";
import { useWsStatus } from "@/lib/ws";

import { BrandSync } from "@/components/brand/brand-sync";
import { Logo } from "@/components/brand/logo";

import { BackendOfflineBanner } from "./backend-offline-banner";

interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** exact match for "/" */
  exact?: boolean;
}

const NAV_ITEMS: readonly NavItem[] = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard, exact: true },
  { href: "/projects", label: "My projects", icon: FolderKanban },
  { href: "/library", label: "Clip library", icon: Clapperboard },
  { href: "/queue", label: "Processing queue", icon: ListVideo },
  { href: "/templates", label: "Brand templates", icon: Palette },
];

const SECONDARY_ITEMS: readonly NavItem[] = [{ href: "/settings", label: "Settings", icon: Settings }];

function isActive(pathname: string, item: NavItem): boolean {
  if (item.exact) return pathname === item.href;
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

// ----------------------------------------------------------------------------- queue badge
function useQueueCounts(): { active: number; attention: number } {
  const { data } = useJobs({ limit: 100 });
  let active = 0;
  let attention = 0;
  for (const job of data ?? []) {
    if (isJobActive(job.status)) active++;
    else if (job.status === "needs_attention") attention++;
  }
  return { active, attention };
}

// ----------------------------------------------------------------------------- pieces
/** Tooltip shown only while the desktop sidebar is collapsed. */
function CollapsedTooltip({ label, enabled, children }: { label: string; enabled: boolean; children: ReactNode }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      {enabled ? (
        <TooltipContent side="right" sideOffset={10}>
          {label}
        </TooltipContent>
      ) : null}
    </Tooltip>
  );
}

function NavLink({
  item,
  active,
  collapsed,
  badge,
  onNavigate,
}: {
  item: NavItem;
  active: boolean;
  collapsed: boolean;
  badge?: ReactNode;
  onNavigate?: () => void;
}) {
  const Icon = item.icon;
  return (
    <CollapsedTooltip label={item.label} enabled={collapsed}>
      <Link
        href={item.href}
        onClick={onNavigate}
        aria-current={active ? "page" : undefined}
        className={cn(
          "group/nav relative flex h-9 items-center gap-3 rounded-lg px-2.5 text-sm font-medium transition-colors duration-150",
          "text-sidebar-foreground/70 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground",
          "focus-visible:ring-2 focus-visible:ring-sidebar-ring/60 focus-visible:outline-none",
          active && "bg-sidebar-accent text-sidebar-accent-foreground",
          "sidebar-collapsed:justify-center sidebar-collapsed:px-0",
        )}
      >
        {active ? (
          <span className="absolute top-2 bottom-2 left-0 w-0.5 rounded-full bg-primary sidebar-collapsed:hidden" aria-hidden />
        ) : null}
        <Icon
          className={cn(
            "size-[18px] shrink-0 transition-colors duration-150",
            active ? "text-primary" : "text-muted-foreground group-hover/nav:text-sidebar-accent-foreground",
          )}
          aria-hidden
        />
        <span className="truncate sidebar-collapsed:hidden">{item.label}</span>
        {badge}
      </Link>
    </CollapsedTooltip>
  );
}

function QueueBadge({ active, attention }: { active: number; attention: number }) {
  if (active === 0 && attention === 0) return null;
  const label = `${active} active job${active === 1 ? "" : "s"}${attention ? `, ${attention} need attention` : ""}`;
  return (
    <>
      <span
        className={cn(
          "ml-auto inline-flex h-5 min-w-5 items-center justify-center gap-1 rounded-full px-1.5 text-[11px] font-semibold tabular-nums sidebar-collapsed:hidden",
          active > 0 ? "bg-primary/15 text-primary" : "bg-warning/15 text-warning",
        )}
        aria-label={label}
      >
        {active > 0 ? (
          <>
            <span className="size-1.5 animate-pulse-dot rounded-full bg-primary" aria-hidden />
            {active}
          </>
        ) : (
          attention
        )}
      </span>
      {/* collapsed: corner dot */}
      <span
        className={cn(
          "absolute top-1.5 right-1.5 hidden size-2 rounded-full ring-2 ring-sidebar sidebar-collapsed:block",
          active > 0 ? "bg-primary" : "bg-warning",
        )}
        aria-hidden
      />
    </>
  );
}

function ConnectionIndicator({ collapsed }: { collapsed: boolean }) {
  const { status, reconnect } = useWsStatus();
  const meta = {
    open: { label: "Connected", dot: "bg-success", hint: `Live updates from ${API_BASE_URL}` },
    connecting: { label: "Connecting…", dot: "bg-warning animate-pulse-dot", hint: `Connecting to ${API_BASE_URL}` },
    reconnecting: {
      label: "Backend offline",
      dot: "bg-destructive animate-pulse-dot",
      hint: `Can't reach ${API_BASE_URL}. Retrying automatically — click to retry now.`,
    },
  }[status];
  const canRetry = status === "reconnecting";

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={canRetry ? reconnect : undefined}
          aria-disabled={!canRetry}
          aria-label={`${meta.label}. ${meta.hint}`}
          className={cn(
            "flex h-8 min-w-0 flex-1 items-center gap-2 rounded-md px-2 text-xs text-muted-foreground transition-colors duration-150",
            canRetry ? "cursor-pointer hover:bg-sidebar-accent hover:text-foreground" : "cursor-default",
            "sidebar-collapsed:flex-none sidebar-collapsed:justify-center sidebar-collapsed:px-0 sidebar-collapsed:size-8",
          )}
        >
          <span className={cn("size-2 shrink-0 rounded-full", meta.dot)} aria-hidden />
          <span className="truncate sidebar-collapsed:hidden">{meta.label}</span>
        </button>
      </TooltipTrigger>
      <TooltipContent side={collapsed ? "right" : "top"} sideOffset={8} className="max-w-64">
        {meta.hint}
      </TooltipContent>
    </Tooltip>
  );
}

function ThemeToggle() {
  const { theme, toggleTheme } = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={toggleTheme}
          aria-label={`Switch to ${next} theme`}
          className="text-muted-foreground hover:text-foreground"
        >
          {theme === "dark" ? <Sun aria-hidden /> : <Moon aria-hidden />}
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top">Switch to {next} theme</TooltipContent>
    </Tooltip>
  );
}

function NewProjectButton({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const pathname = usePathname();
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    onNavigate?.();
    if (pathname === "/") {
      // Already on the dashboard: focus the URL input instead of navigating.
      e.preventDefault();
      window.history.replaceState(null, "", NEW_PROJECT_HREF);
      requestNewProjectFocus();
    }
  };
  return (
    <CollapsedTooltip label="New project" enabled={collapsed}>
      <Link
        href={NEW_PROJECT_HREF}
        onClick={onClick}
        className={cn(
          "flex h-9 items-center justify-center gap-2 rounded-lg bg-primary-solid px-3 text-sm font-medium text-primary-foreground shadow-sm",
          "transition-[background-color,box-shadow,transform] duration-150 hover:bg-primary/90 active:translate-y-px",
          "focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-offset-2 focus-visible:ring-offset-sidebar focus-visible:outline-none",
          "glow-primary sidebar-collapsed:px-0",
        )}
      >
        <Plus className="size-4 shrink-0" aria-hidden />
        <span className="sidebar-collapsed:hidden">New project</span>
      </Link>
    </CollapsedTooltip>
  );
}

// ----------------------------------------------------------------------------- sidebar body
function SidebarBody({
  desktop,
  onNavigate,
}: {
  /** desktop sidebar (collapsible) vs mobile sheet */
  desktop: boolean;
  onNavigate?: () => void;
}) {
  const pathname = usePathname();
  const { collapsed: collapsedPref, toggleCollapsed } = useSidebarCollapsed();
  const collapsed = desktop && collapsedPref;
  const queue = useQueueCounts();

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-14 items-center px-4 sidebar-collapsed:justify-center sidebar-collapsed:px-0">
        <Link
          href="/"
          onClick={onNavigate}
          className="rounded-lg focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:outline-none"
          aria-label="Clipper — Dashboard"
        >
          <Logo collapsedHidden="sidebar-collapsed:hidden" />
        </Link>
      </div>

      <div className="px-3 pt-2 pb-3 sidebar-collapsed:px-3.5">
        <NewProjectButton collapsed={collapsed} onNavigate={onNavigate} />
      </div>

      <nav aria-label="Main" className="flex-1 space-y-0.5 overflow-y-auto px-3 py-1 sidebar-collapsed:px-3.5">
        {NAV_ITEMS.map((item) => (
          <NavLink
            key={item.href}
            item={item}
            active={isActive(pathname, item)}
            collapsed={collapsed}
            onNavigate={onNavigate}
            badge={item.href === "/queue" ? <QueueBadge {...queue} /> : undefined}
          />
        ))}
      </nav>

      <div className="space-y-0.5 px-3 pb-2 sidebar-collapsed:px-3.5">
        {SECONDARY_ITEMS.map((item) => (
          <NavLink
            key={item.href}
            item={item}
            active={isActive(pathname, item)}
            collapsed={collapsed}
            onNavigate={onNavigate}
          />
        ))}
      </div>

      <div className="flex items-center gap-1 border-t border-sidebar-border px-3 py-2.5 sidebar-collapsed:flex-col sidebar-collapsed:px-0">
        <ConnectionIndicator collapsed={collapsed} />
        <ThemeToggle />
        {desktop ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={toggleCollapsed}
                aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                className="text-muted-foreground hover:text-foreground"
              >
                {collapsed ? <PanelLeftOpen aria-hidden /> : <PanelLeftClose aria-hidden />}
              </Button>
            </TooltipTrigger>
            <TooltipContent side={collapsed ? "right" : "top"}>
              {collapsed ? "Expand sidebar" : "Collapse sidebar"}
            </TooltipContent>
          </Tooltip>
        ) : null}
      </div>
    </div>
  );
}

// ----------------------------------------------------------------------------- shell
/** App chrome: collapsible desktop sidebar, mobile top bar + sheet, and the main content area. */
export function AppShell({ children }: { children: ReactNode }) {
  const [mobileOpen, setMobileOpen] = useState(false);

  return (
    <div className="flex min-h-svh bg-background">
      <BrandSync />
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-primary-solid px-3 py-2 text-sm text-primary-foreground focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to content
      </a>

      <aside
        data-desktop-sidebar
        className="sticky top-0 hidden h-svh w-60 shrink-0 border-r border-sidebar-border bg-sidebar transition-[width] duration-200 ease-out md:block sidebar-collapsed:w-[68px]"
      >
        <SidebarBody desktop />
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-2 border-b border-border bg-background/80 px-3 backdrop-blur-md md:hidden">
          <Button variant="ghost" size="icon" onClick={() => setMobileOpen(true)} aria-label="Open navigation">
            <Menu aria-hidden />
          </Button>
          <Link href="/" aria-label="Clipper — Dashboard" className="rounded-lg">
            <Logo />
          </Link>
        </header>

        <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
          <SheetContent side="left" className="w-72 border-sidebar-border bg-sidebar p-0 sm:max-w-72" showCloseButton={false}>
            <SheetTitle className="sr-only">Navigation</SheetTitle>
            <SheetDescription className="sr-only">Main navigation of Clipper</SheetDescription>
            <SidebarBody desktop={false} onNavigate={() => setMobileOpen(false)} />
          </SheetContent>
        </Sheet>

        <BackendOfflineBanner />

        <main id="main" tabIndex={-1} className="flex-1 outline-none">
          {children}
        </main>
      </div>
    </div>
  );
}
