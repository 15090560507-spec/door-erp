import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/",
    name: "西州将军铜门协同平台",
    short_name: "西州将军",
    lang: "zh-CN",
    start_url: "/",
    scope: "/",
    display: "standalone",
    background_color: "#f2f2f7",
    theme_color: "#18181b",
    icons: [192, 512].map(size => ({
      src: `/erp-icon/${size}`,
      sizes: `${size}x${size}`,
      type: "image/png",
    })),
  };
}
