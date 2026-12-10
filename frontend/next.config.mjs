/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // The backend has no authentication in M1 and binds to 127.0.0.1 only.
  // Proxying API calls through the dev server avoids CORS surprises and keeps
  // the backend origin out of browser-facing code.
  async rewrites() {
    const backend = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";
    return [
      {
        source: "/api/:path*",
        destination: `${backend}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
