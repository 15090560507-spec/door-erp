"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/hooks/useAuth";
import LoginForm from "@/components/LoginForm";
import WeixinCadFile from "@/components/WeixinCadFile";

export default function Home() {
  const { user, loading, setModule } = useAuth();
  const router = useRouter();
  const [cadKey, setCadKey] = useState("");

  useEffect(() => {
    if (loading || !user) return;
    // Only accept known ERP destinations, never a caller-supplied redirect URL.
    const wx = new URLSearchParams(window.location.search).get("wx") || "";
    if (/^dxf-[a-f0-9]{32}$/.test(wx)) {
      setCadKey(wx.slice(4));
    } else if (wx === "render" || wx === "quote") {
      setModule(wx === "render" ? "效果渲染" : "报价系统");
      router.replace(wx === "render" ? "/render" : "/quote");
    } else if (wx === "entry" || wx === "drafts" || /^[a-f0-9]{24}$/.test(wx)) {
      setModule("图纸信息录入");
      router.replace(wx === "entry" ? "/dashboard" : "/dashboard?wx=" + wx);
    } else {
      router.replace("/dashboard");
    }
  }, [user, loading, router, setModule]);

  if (user && !loading && cadKey) return <WeixinCadFile key={user.uid + cadKey} id={cadKey} />;

  if (loading || user) {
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
