#!/bin/bash
# Publish spec-editor: pip package + VSCode extension + git push.
# Usage: bash scripts/publish.sh
#
# Steps:
#   1. Build Python package
#   2. Ask for confirmation
#   3. Publish to PyPI (asks for API token)
#   4. Build & publish VSCode extension (asks for PAT)
#   5. Git commit version bumps & push
#
# All secret prompts (tokens) are interactive — not stored anywhere.

set -e

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VERSION=$(cat VERSION)
echo "============================================"
echo "  spec-editor release v$VERSION"
echo "============================================"
echo ""

# ── Step 1: Confirm version ──
read -p "Release version $VERSION? [y/N] " CONFIRM
if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
    echo "Aborted."
    exit 0
fi

# ── Step 2: Build Python package ──
echo ""
echo "[1/5] Building Python package..."
# @implements COM-1341 -- the wheel must carry the frontend export.
npm ci --prefix packages/frontend
npm run export --prefix packages/frontend
rm -rf src/ui/frontend_dist
mkdir -p src/ui/frontend_dist
cp -R packages/frontend/out/. src/ui/frontend_dist/
# @implements COM-2055 -- the wheel bundles the current VS Code extension .vsix.
npm ci --prefix packages/vscode-extension
npm run build --prefix packages/vscode-extension
(cd packages/vscode-extension && npx --yes @vscode/vsce package --no-dependencies)
if command -v uv >/dev/null 2>&1; then
    uv build --no-build-isolation --python .venv/bin/python
else
    .venv/bin/python -I -m build
fi
.venv/bin/python scripts/check_wheel_frontend.py "dist/spec_editor-$VERSION-py3-none-any.whl" || {
    echo "Wheel rejected: no frontend inside. Aborting before upload."
    exit 1
}
echo "  -> dist/spec_editor-$VERSION-py3-none-any.whl"
echo "  -> dist/spec_editor-$VERSION.tar.gz"

# ── Directory plugins: each one builds and checks its own wheel ──
for hook in plugins/*/scripts/publish_wheel.sh; do
    [ -f "$hook" ] || continue
    bash "$hook" || {
        echo "  $hook rejected its wheel; nothing was published."
        exit 1
    }
done

# ── Step 3: Publish to PyPI ──
echo ""
echo "[2/5] Publishing to PyPI..."
echo "  (you will be prompted for your PyPI API token)"
.venv/bin/python -m twine upload "dist/spec_editor-$VERSION-py3-none-any.whl" "dist/spec_editor-$VERSION.tar.gz"
echo "  -> https://pypi.org/project/spec-editor/$VERSION/"

# ── Step 4: Build & publish VSCode extension ──
echo ""
echo "[3/5] Building VSCode extension..."
cd packages/vscode-extension
npm run build
echo ""

echo "[4/5] Publishing VSCode extension..."
echo "  (you will be prompted for your VSCode Marketplace PAT)"
npx vsce publish
echo "  -> https://marketplace.visualstudio.com/items?itemName=spec-editor.spec-editor-vscode"
cd "$ROOT"

# ── Step 5: Review changes before git commit ──
echo ""
echo "[5/6] Reviewing changes before commit..."
echo ""

# Show all modified and untracked files (excluding gitignored)
echo "--- Modified files ---"
git diff --name-status
echo ""
echo "--- Untracked files (not gitignored) ---"
git ls-files --others --exclude-standard
echo ""

# Show full diff for review
echo "--- Full diff ---"
git diff
echo ""

read -p "Review complete. Proceed with commit? [y/N] " REVIEW_OK
if [[ ! "$REVIEW_OK" =~ ^[Yy]$ ]]; then
    echo "Aborted before commit."
    exit 0
fi

# ── Step 6: Git commit & push ──
echo ""
echo "[6/6] Git commit & push..."
git add VERSION pyproject.toml packages/vscode-extension/package.json \
        packages/vscode-extension/spec-editor-vscode-*.vsix 2>/dev/null || true
if git diff --cached --quiet; then
    echo "  Nothing to commit."
else
    git commit -m "Release v$VERSION"
fi

read -p "Push to origin/main? [y/N] " PUSH
if [[ "$PUSH" =~ ^[Yy]$ ]]; then
    git push origin main
    echo "  -> Pushed to origin/main"
else
    echo "  Skipped push. Run 'git push' manually when ready."
fi

echo ""
echo "============================================"
echo "  Release v$VERSION complete!"
echo "============================================"
