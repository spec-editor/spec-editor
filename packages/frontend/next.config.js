// @implements CA-008
/** @type {import('next').NextConfig} */
// @implements REQ-112 -- the MCP address is the stand's mcp_url (HOST-*),
// passed in by the deploy; there is no port fallback.
const mcpUrl = process.env.SPEC_MCP_URL;
const isStatic = !!process.env.STATIC_EXPORT;

// @implements REQ-125 -- build directory comes from SPEC_NEXT_DIST_DIR;
// unset or empty means the default `.next`.
const distDir = process.env.SPEC_NEXT_DIST_DIR || ".next";

// @implements REQ-219 -- the export carries the revision it was built from
// (the deploy's build id or the source tree's marker) for the UI to show.
function buildRevision() {
  if (process.env.SPEC_NEXT_BUILD_ID) return process.env.SPEC_NEXT_BUILD_ID;
  // The declared build runs in the deploy snapshot before deploy-local.sh.
  // That build receives its snapshot id directly from the deploy runner.
  if (process.env.DEPLOY_SNAPSHOT_REVISION_ID) return process.env.DEPLOY_SNAPSHOT_REVISION_ID;
  // A supervisor-started UI rebuilds from the promoted tree without a deploy
  // environment. Its marker identifies that source even without a .git directory.
  const marker = require("node:path").resolve(__dirname, "../../.blue-revision.json");
  if (require("node:fs").existsSync(marker)) {
    const { revision } = JSON.parse(require("node:fs").readFileSync(marker, "utf8"));
    if (typeof revision !== "string" || !revision.trim()) throw new Error("Frontend source marker has no revision");
    return revision;
  }
  // @implements REQ-218 -- the stamp is the promoted revision, never the git
  // commit of the working tree; a build with no revision source is unstamped.
  return "static-export";
}

function buildCommit() {
  try {
    return require("node:child_process").execSync("git rev-parse HEAD", { cwd: __dirname }).toString().trim();
  } catch {
    return "static-export";
  }
}

const nextConfig = {
  distDir,
  env: {
    NEXT_PUBLIC_BUILD_REVISION: buildRevision(),
    NEXT_PUBLIC_BUILD_TIME: new Date().toISOString(),
    NEXT_PUBLIC_BUILD_COMMIT: buildCommit(),
  },
  output: isStatic ? "export" : undefined,
  // Empty assetPrefix for static export — relative paths work everywhere
  assetPrefix: isStatic ? "" : undefined,

  // @implements COM-065 -- Next's default buildId is a random string
  // generated fresh on every `next build`, embedded into `_next/static/`
  // chunk paths and HTML. Left at the default, two exports of the exact
  // same commit produce different bytes, so the aggregated sha256 the
  // deploy script (scripts/deploy-local.sh) computes over `out/` would
  // never reproduce across runs. Pinning the buildId to the current git
  // commit (falling back to a fixed string outside a git checkout) makes
  // the export byte-for-byte identical for a given commit.
  generateBuildId: async () => {
    // @implements REQ-131 -- the route paths and the hint name the same build.
    return buildRevision();
  },

  // Bundle everything into fewer chunks
  experimental: {
    optimizePackageImports: ["mermaid"],
    externalDir: true,
  },

  // @implements REQ-006 — "the attribute MUST be present in production
  // builds (not stripped by the bundler) because breakpoint `about`
  // bindings resolve through it".
  //
  // Nothing else in this build touches JSX props on the way out: SWC's
  // minifier only renames bindings (prop keys stay the string literals
  // they are), there is no Babel config, and no CSS-in-JS library filtering
  // props. `reactRemoveProperties` is the one switch that deletes props by
  // regex — off by default, and pinned off here so that turning it on is a
  // decision somebody makes against this comment rather than a default
  // somebody flips without knowing what depends on it. Turning it on with
  // a custom pattern is fine as long as that pattern cannot match
  // `data-spec-id`.
  compiler: {
    reactRemoveProperties: false,
  },

  // @implements COM-510 -- the verification copy of the tree links
  // `node_modules` in as a symlink to the original checkout. With webpack's
  // default `resolve.symlinks: true`, `react` resolves to a path outside the
  // project, so Next bundles it into the page instead of treating it as an
  // external, and SSR of `/` then runs on a second copy of React ("Invalid
  // hook call", "Cannot read properties of null (reading 'useContext')").
  // Keeping the symlinked path makes both share the one installed React.
  // Server build only: in the browser bundle Next aliases `react-dom` to its
  // real path, so keeping `react` on the symlinked path there loads a second
  // React next to it, `_app` dies on its first hook and
  // `window.__specEditor.plugins` never reaches "ready".
  // Hook-using library: load it through Node on the server so it shares the
  // single installed React instead of a bundled second copy (prerender of `/`
  // died with "Cannot read properties of null (reading 'useMemo')").
  serverExternalPackages: ["@xyflow/react"],
  webpack: (config, { isServer }) => {
    if (isServer) config.resolve.symlinks = false;
    config.resolve.alias = {
      ...(config.resolve.alias || {}),
      "@spec-editor/sdk-web": require("node:path").resolve(__dirname, "../sdk-web/src/index.ts"),
    };
    // The verify copy preserves Node import paths through linked packages.
    // Loaders must use those paths too: resolving them back to the live tree
    // loads a second mini-css-extract-plugin with a different context symbol.
    config.resolveLoader.symlinks = false;
    return config;
  },

  async rewrites() {
    if (!mcpUrl) return [];
    return [
      {
        source: "/api/mcp",
        destination: mcpUrl,
      },
    ];
  },
};

module.exports = nextConfig;
