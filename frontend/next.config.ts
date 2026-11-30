import type { NextConfig } from "next";

const backendOrigin = process.env.BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  // SSE (frames / monitor stream) を reverse proxy が gzip バッファリングすると
  // browser 側 fetch stream が無期限に固まるため、圧縮を無効化する。
  compress: false,
  async rewrites() {
    return [
      // 通常 REST API / frames SSE (frontend lib/api の same-origin `/api/*` fetch)。
      // BACKEND_ORIGIN (既定 http://127.0.0.1:8000) への reverse proxy (Phase 3 結線)。
      // Basic 認証はbackend の 401 + WWW-Authenticate challenge を透過し、browser 側で入力させる。
      { source: "/api/:path*", destination: `${backendOrigin}/api/:path*` },
      // AG-UI 専用プロキシ（Browser -> Next -> Backend /agui）。
      // HttpAgent は SSE の Content-Type を strict に検査するため専用 route を使う。
      { source: "/backend-agui", destination: `${backendOrigin}/agui` },
      // 開発中の切り分けのため /backend/* ホストプロキシも維持する（rewrites は dev/build 両方で有効）。
      { source: "/backend/", destination: backendOrigin },
      { source: "/backend/:path*", destination: `${backendOrigin}/:path*` },
    ];
  },
};

export default nextConfig;
