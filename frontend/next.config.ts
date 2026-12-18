import type { NextConfig } from "next";

const rawBackendOrigin = process.env.BACKEND_ORIGIN ?? "https://verifix-api.japaneast.cloudapp.azure.com";
const backendOrigin = rawBackendOrigin.replace(/\/+$/, "");

const nextConfig: NextConfig = {
  env: {
    VERIFIX_API_URL: process.env.VERIFIX_API_URL ?? "",
  },
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${backendOrigin}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
