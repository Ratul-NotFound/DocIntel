"use client";

import { useQuery } from "@tanstack/react-query";
import {
  CheckSquare,
  FileText,
  GitCompareArrows,
  Search,
  Upload,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { apiClient } from "@/lib/api/client";

const NAV_ITEMS = [
  { href: "/documents", label: "Documents", Icon: FileText },
  { href: "/upload", label: "Upload", Icon: Upload },
  { href: "/review-queue", label: "Review Queue", Icon: CheckSquare },
  { href: "/search", label: "Search", Icon: Search },
  { href: "/cross-verify", label: "Cross-Verify", Icon: GitCompareArrows },
] as const;

function isNavActive(pathname: string, href: string): boolean {
  if (href === "/documents" && pathname === "/") {
    return true;
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: () => apiClient.getHealth(),
    refetchInterval: 30_000,
    retry: 0,
  });

  const reviewCountQuery = useQuery({
    queryKey: ["review-queue-count"],
    queryFn: () => apiClient.getReviewQueue({ limit: 1, offset: 0 }),
    refetchInterval: 20_000,
    retry: 0,
  });

  const reviewTotal = reviewCountQuery.data?.total ?? null;
  const healthStatus = healthQuery.data?.status ?? (healthQuery.isError ? "down" : null);

  return (
    <div className="min-h-screen bg-canvas text-ink lg:flex">
      {/* Desktop Left Sidebar */}
      <aside className="hidden lg:flex lg:w-60 lg:shrink-0 lg:flex-col lg:border-r lg:border-line lg:bg-surface">
        <div className="flex h-14 items-center gap-2.5 border-b border-line px-4">
          <div className="flex h-7 w-7 items-center justify-center rounded-md bg-indigo-600 text-xs font-semibold text-white">
            DI
          </div>
          <div>
            <div className="text-sm font-semibold tracking-tight text-ink">DocIntel</div>
            <div className="text-[11px] text-ink-muted">Document Operations</div>
          </div>
        </div>

        <nav aria-label="Primary navigation" className="flex-1 space-y-1 p-3">
          {NAV_ITEMS.map(({ href, label, Icon }) => {
            const active = isNavActive(pathname, href);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={`flex items-center justify-between rounded-[6px] px-3 py-2 text-sm font-medium transition-colors ${
                  active
                    ? "bg-[var(--accent-subtle)] text-[var(--accent-text)]"
                    : "text-ink-secondary hover:bg-surface-hover hover:text-ink"
                }`}
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>{label}</span>
                </span>
                {href === "/review-queue" && reviewTotal !== null && reviewTotal > 0 ? (
                  <span className="rounded-full border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--status-warning-text)] tabular-nums">
                    {reviewTotal}
                  </span>
                ) : null}
              </Link>
            );
          })}
        </nav>

        <div className="border-t border-line p-3">
          <div className="flex items-center justify-between rounded-[6px] bg-surface-subtle px-3 py-2 text-xs">
            <span className="text-ink-secondary">API Status</span>
            {healthStatus === "ok" ? (
              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--status-success-text)]">
                <span className="h-2 w-2 rounded-full bg-green-600" aria-hidden="true" />
                Healthy
              </span>
            ) : healthStatus === "degraded" ? (
              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--status-warning-text)]">
                <span className="h-2 w-2 rounded-full bg-amber-500" aria-hidden="true" />
                Degraded
              </span>
            ) : healthStatus === "down" ? (
              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--status-error-text)]">
                <span className="h-2 w-2 rounded-full bg-red-600" aria-hidden="true" />
                Offline
              </span>
            ) : (
              <span className="text-ink-muted">Checking…</span>
            )}
          </div>
        </div>
      </aside>

      {/* Mobile/Tablet Top Navigation */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="border-b border-line bg-surface lg:hidden">
          <div className="flex items-center justify-between px-4 py-2.5">
            <Link href="/documents" className="flex items-center gap-2">
              <div className="flex h-7 w-7 items-center justify-center rounded-md bg-indigo-600 text-xs font-semibold text-white">
                DI
              </div>
              <span className="text-sm font-semibold text-ink">DocIntel</span>
            </Link>
            <span className="text-xs text-ink-muted">
              {healthStatus === "ok"
                ? "API Healthy"
                : healthStatus === "down"
                  ? "API Offline"
                  : ""}
            </span>
          </div>
          <nav
            aria-label="Mobile navigation"
            className="flex items-center gap-1 overflow-x-auto border-t border-line px-3 py-1.5"
          >
            {NAV_ITEMS.map(({ href, label, Icon }) => {
              const active = isNavActive(pathname, href);
              return (
                <Link
                  key={href}
                  href={href}
                  aria-current={active ? "page" : undefined}
                  className={`flex shrink-0 items-center gap-1.5 rounded-[6px] px-2.5 py-1.5 text-xs font-medium ${
                    active
                      ? "bg-[var(--accent-subtle)] text-[var(--accent-text)]"
                      : "text-ink-secondary hover:bg-surface-hover"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{label}</span>
                  {href === "/review-queue" && reviewTotal !== null && reviewTotal > 0 ? (
                    <span className="font-mono text-[11px] font-semibold">
                      ({reviewTotal})
                    </span>
                  ) : null}
                </Link>
              );
            })}
          </nav>
        </header>

        <main className="mx-auto w-full max-w-[1440px] flex-1 p-4 sm:p-6">
          {children}
        </main>
      </div>
    </div>
  );
}
