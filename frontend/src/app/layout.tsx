import type { Metadata } from "next";
import { AuthProvider } from "@/hooks/useAuth";
import AppShell from "@/components/AppShell";
import "./globals.css";
import "./production-workspace.css";

export const metadata: Metadata = {
  title: "西州将军 | 协同平台",
  description: "西州将军铜门 - 生产图纸协同系统",
  appleWebApp: { capable: true, title: "西州将军" },
  icons: { apple: { url: "/erp-icon/180", sizes: "180x180", type: "image/png" } },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <body className="antialiased">
        <AuthProvider><AppShell>{children}</AppShell></AuthProvider>
      </body>
    </html>
  );
}
