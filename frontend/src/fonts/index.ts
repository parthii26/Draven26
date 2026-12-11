/**
 * Self-hosted fonts.
 *
 * `next/font/google` downloads at build time from fonts.googleapis.com, which
 * fails the build on any machine that cannot reach Google. These woff2 files are
 * instead committed to the repository and loaded with `next/font/local`, so the
 * build is hermetic and no font request ever leaves the browser at runtime.
 *
 * Files come from @fontsource (weights split from the upstream variable fonts)
 * and are redistributed under the SIL Open Font License — see OFL-*.txt.
 */
import localFont from "next/font/local";

/** Body and UI text. Weights 400–700 cover every weight the design uses. */
export const inter = localFont({
  src: [
    { path: "./inter-latin-400.woff2", weight: "400", style: "normal" },
    { path: "./inter-latin-500.woff2", weight: "500", style: "normal" },
    { path: "./inter-latin-600.woff2", weight: "600", style: "normal" },
    { path: "./inter-latin-700.woff2", weight: "700", style: "normal" },
  ],
  variable: "--font-inter",
  display: "swap",
  // Metrics-matched fallback so there is no layout shift before the webfont loads.
  fallback: ["system-ui", "-apple-system", "Segoe UI", "Roboto", "Arial", "sans-serif"],
  adjustFontFallback: false,
  preload: true,
});

/** Headings only — 600 and 700 are all the typographic scale needs. */
export const manrope = localFont({
  src: [
    { path: "./manrope-latin-600.woff2", weight: "600", style: "normal" },
    { path: "./manrope-latin-700.woff2", weight: "700", style: "normal" },
  ],
  variable: "--font-manrope",
  display: "swap",
  fallback: ["system-ui", "-apple-system", "Segoe UI", "Roboto", "Arial", "sans-serif"],
  adjustFontFallback: false,
  preload: true,
});
