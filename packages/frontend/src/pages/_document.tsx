/** @implements CON-101 — inline script sets data-theme before first paint. */
import { Html, Head, Main, NextScript } from "next/document";
import { THEME_INIT_SCRIPT } from "@/styles/themeChoice";

export default function Document() {
  return (
    <Html lang="en">
      <Head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </Head>
      <body>
        <Main />
        <NextScript />
      </body>
    </Html>
  );
}
