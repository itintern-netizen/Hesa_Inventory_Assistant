import type { NextConfig } from "next";

// FastAPI (app/main.py) owns all data, sessions and agents. The browser only ever talks to this
// Next.js server, which forwards /api and /invoice to FastAPI, so the httpOnly session cookie stays
// same-origin. Next.js itself never connects to the database or the model.
const BACKEND = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  allowedDevOrigins: ["127.0.0.1"],
  devIndicators: false, // the dev badge covers the bottom navigation
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${BACKEND}/api/:path*` },
      { source: "/invoice/:id", destination: `${BACKEND}/invoice/:id` },
      { source: "/app.css", destination: `${BACKEND}/app.css` }, // the invoice page's stylesheet
    ];
  },
};

export default nextConfig;
