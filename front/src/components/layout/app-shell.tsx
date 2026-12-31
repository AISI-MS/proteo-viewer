/**
 * Global application shell aligned with MSRyzen's calm monochrome chrome.
 * Automatically collapses top chrome when rendered inside an embedded iframe (?embed=1 or iframe host)
 * so researchers inside MSRyzen's right-hand Workbench see data and charts immediately.
 */
import { Outlet, useParams, useSearchParams } from "react-router-dom";
import { Bot, Database, FlaskConical, Microscope } from "lucide-react";
import { cn } from "@/lib/utils";
import { ThemeToggle } from "@/features/theme/ThemeToggle";
import { TransitionNavLink } from "@/features/page-transition";

function isEmbeddedFrame(searchParams: URLSearchParams): boolean {
  if (searchParams.get("embed") === "1") return true;
  if (searchParams.get("embed") === "0") return false;
  try {
    return typeof window !== "undefined" && window.self !== window.top;
  } catch {
    return true;
  }
}

export function AppShell() {
  const { slug } = useParams();
  const [searchParams] = useSearchParams();
  const embedded = isEmbeddedFrame(searchParams);

  return (
    <div className="min-h-screen bg-background text-foreground">
      {!embedded && (
        <header className="sticky top-0 z-40 flex h-12 items-center border-b border-border bg-background/95 px-5 backdrop-blur-sm">
          <TransitionNavLink to="/" className="flex items-center gap-2.5">
            <div className="flex h-7 w-7 items-center justify-center rounded-md bg-foreground text-background">
              <Microscope className="h-4 w-4" strokeWidth={1.75} />
            </div>
            <span className="text-sm font-semibold tracking-tight">Proteo-Viewer</span>
          </TransitionNavLink>

          <nav className="ml-6 flex items-center gap-1 text-[13px]">
            <HeaderLink to="/datasets" icon={<Database className="h-3.5 w-3.5" />}>
              Datasets
            </HeaderLink>
            <HeaderLink to="/agent-import-cases" icon={<Bot className="h-3.5 w-3.5" />}>
              Agent Cases
            </HeaderLink>
            {slug && (
              <HeaderLink to={`/datasets/${slug}`} icon={<FlaskConical className="h-3.5 w-3.5" />}>
                {slug}
              </HeaderLink>
            )}
          </nav>

          <div className="ml-auto pl-3">
            <ThemeToggle />
          </div>
        </header>
      )}

      <main
        className={cn(
          "mx-auto max-w-[1440px]",
          embedded ? "px-3.5 py-3" : "px-6 py-6",
        )}
      >
        <Outlet />
      </main>
    </div>
  );
}

function HeaderLink({
  to,
  children,
  icon,
}: {
  to: string;
  children: React.ReactNode;
  icon?: React.ReactNode;
}) {
  return (
    <TransitionNavLink
      to={to}
      className={({ isActive }) =>
        cn(
          "flex items-center gap-1.5 rounded-md px-2.5 py-1.5 font-medium text-muted-foreground transition-colors",
          "hover:bg-accent hover:text-foreground",
          isActive && "bg-secondary text-foreground",
        )
      }
    >
      {icon}
      <span className="max-w-[220px] truncate">{children}</span>
    </TransitionNavLink>
  );
}
