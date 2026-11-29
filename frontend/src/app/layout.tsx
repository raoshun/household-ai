import type { Metadata } from "next";
import "./globe.css";

export const metadata: Metadata = {
  title: "Household AI",
  description: "家庭内ルールエージェント Household AI Web UI",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ja">
      <body>{children}</body>
    </html>
  );
}
