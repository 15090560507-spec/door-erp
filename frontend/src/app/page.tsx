"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/hooks/useAuth";
import LoginForm from "@/components/LoginForm";

export default function Home() {
  const { user, loading, setModule } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (loading || !user) return;
    // Only accept known ERP destinations, never a caller-supplied redirect URL.
    const wx = new URLSearchParams(window.location.search).get("wx") || "";
    if (wx === "render" || wx === "quote") {
      setModule(wx === "render" ? "效果渲染" : "报价系统");
      router.replace(wx === "render" ? "/render" : "/quote");
    } else if (wx === "entry" || wx === "drafts" || /^[a-f0-9]{24}$/.test(wx)) {
      setModule("图纸信息录入");
      router.replace(wx === "entry" ? "/dashboard" : "/dashboard?wx=" + wx);
    } else {
      router.replace("/dashboard");
    }
  }, [user, loading, router, setModule]);

  if (loading) {
    return (
      <div style={{
        minHeight: "100vh", display: "flex", alignItems: "center",
        justifyContent: "center", background: "#F2F2F7"
      }}>
        <p style={{ color: "#8E8E93" }}>加载中...</p>
      </div>
    );
  }

  return <LoginForm />;
}
