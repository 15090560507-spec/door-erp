import { ImageResponse } from "next/og";

const sizes = ["180", "192", "512"];
export function generateStaticParams() {
  return sizes.map(size => ({ size }));
}

export async function GET(_request: Request, { params }: { params: Promise<{ size: string }> }) {
  const { size } = await params;
  if (!sizes.includes(size)) return new Response(null, { status: 404 });
  const width = Number(size);
  const gold = "#f3ca91";
  return new ImageResponse(
    <div style={{ display: "flex", width, height: width, alignItems: "center", justifyContent: "center", background: "#18181b" }}>
      <div style={{ display: "flex", width: width * .60, height: width * .68, border: width * .037 + "px solid " + gold,
        justifyContent: "space-between", padding: width * .035 }}>
        {["flex-end", "flex-start"].map(align => (
          <div key={align} style={{ display: "flex", width: "47%", height: "100%", justifyContent: align,
            alignItems: "center", background: "#b86841", padding: width * .026 }}>
            <div style={{ width: width * .037, height: width * .15, background: gold }} />
          </div>
        ))}
      </div>
    </div>,
    { width, height: width }
  );
}
