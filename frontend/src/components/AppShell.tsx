"use client";

import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import TopNav from "@/components/TopNav";
import dynamic from "next/dynamic";
import { AssistantTask, canUseAssistant } from "@/hooks/useAssistantTask";
import { useAuth } from "@/hooks/useAuth";
import { canAccessManagementPath, isManagementPath } from "@/lib/managementAccess";

const COLLAPSED_KEY = "door_sidebar_collapsed_v1";
const AssistantWorkspace = dynamic(() => import("@/components/AssistantWorkspace"), { ssr: false });
const COLLAPSED_EVENT = "door-sidebar-collapsed-change";

function subscribeCollapsed(callback: () => void) {
  window.addEventListener("storage", callback);
  window.addEventListener(COLLAPSED_EVENT, callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener(COLLAPSED_EVENT, callback);
  };
}

function getCollapsedSnapshot() {
  return localStorage.getItem(COLLAPSED_KEY) === "1";
}

export default function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, loading, setModule } = useAuth();
  const [pageTask, setPageTask] = useState("");
  const collapsed = useSyncExternalStore(subscribeCollapsed, getCollapsedSnapshot, () => false);
  const [mobileState, setMobileState] = useState({ open: false, pathname });
  const mobileOpen = mobileState.open && mobileState.pathname === pathname;
  const managementPath = isManagementPath(pathname);
  const managementBlocked = Boolean(user && managementPath && !canAccessManagementPath(user, pathname));

  useEffect(() => {
    if (!managementPath || loading) return;
    if (!user) {
      router.replace("/");
      return;
    }
    if (managementBlocked) {
      setModule("任务总览");
      router.replace("/dashboard");
    }
  }, [loading, managementBlocked, managementPath, router, setModule, user]);

  useEffect(() => {
    if (!mobileOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileState({ open: false, pathname });
    };
    document.body.classList.add("app-drawer-open");
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.classList.remove("app-drawer-open");
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [mobileOpen, pathname]);

  const toggleCollapsed = () => {
    localStorage.setItem(COLLAPSED_KEY, collapsed ? "0" : "1");
    window.dispatchEvent(new Event(COLLAPSED_EVENT));
  };

  if (pathname === "/") return children;
  if (managementPath && (loading || !user || managementBlocked)) return null;
  if (!user) return children;

  return (
    <div className={`app-shell ${collapsed ? "app-shell--collapsed" : ""}`}>
      <TopNav
        collapsed={collapsed}
        mobileOpen={mobileOpen}
        onCloseMobile={() => setMobileState({ open: false, pathname })}
        onToggleCollapsed={toggleCollapsed}
        onOpenMobile={() => setMobileState({ open: true, pathname })}
      />
      <div className="app-shell__content">
        <AssistantTask.Provider value={setPageTask}>
          <div key={pathname} className="app-route-enter">{children}</div>
        </AssistantTask.Provider>
        {canUseAssistant(user.role) && <AssistantWorkspace key={user.uid} pageTask={pageTask} />}
      </div>
    </div>
  );
}
