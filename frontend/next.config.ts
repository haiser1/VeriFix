import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  env: {
    VERIFIX_API_URL: process.env.VERIFIX_API_URL ?? "",
  },
};

export default nextConfig;
