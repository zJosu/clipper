import type { NextConfig } from "next";

/**
 * ClipStudio AI is a client-driven app talking to a local FastAPI backend, so
 * Cache Components / PPR are intentionally off: pages fetch through React Query,
 * and hidden-route <Activity> preservation would keep <video> elements alive.
 */
const nextConfig: NextConfig = {
  reactStrictMode: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
