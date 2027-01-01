"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/hooks/useAuth";
import { canUseAssistant } from "@/hooks/useAssistantTask";

export default function AssistantPage() {
  const { user, loading } = useAuth();
  const router = useRouter();
  useEffect(() => {
    if (!loading && !canUseAssistant(user?.role)) router.replace(user ? "/dashboard" : "/");
  }, [loading, router, user]);
  // The same mounted workspace handles the full page and the business drawer.
  return null;
}
