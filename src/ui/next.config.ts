import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Environment variables available on the server (API routes)
  // These are read from .env.local or system environment
  env: {
    MONGODB_URI: process.env.MONGODB_URI,
    DATABASE_NAME: process.env.DATABASE_NAME,
    COINDCX_API_KEY: process.env.COINDCX_API_KEY,
    COINDCX_API_SECRET: process.env.COINDCX_API_SECRET,
  },
};

export default nextConfig;
