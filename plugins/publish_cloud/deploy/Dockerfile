FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir aiohttp redis pyyaml python-frontmatter pydantic zstandard backports.zstd

# Minimal OSS runtime modules imported by plugins.publish_cloud
RUN mkdir -p src && touch src/__init__.py
COPY src/tracing.py src/tracing.py
COPY src/events/ src/events/
COPY src/export/publish_snapshot.py src/export/publish_snapshot.py

# Hosted Publish Cloud Service + real Spec Editor frontend, Atlas plugin, & Feedback SDK bundles
COPY plugins/publish_cloud/ plugins/publish_cloud/
COPY packages/frontend/out/ packages/frontend/out/
COPY plugins/atlas/dist-plugin/ plugins/atlas/dist-plugin/
COPY packages/sdk-web/dist/ packages/sdk-web/dist/

ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8090 \
    SPEC_EDITOR_PUBLISH_BASE_URL=https://publish.spec-editor.com \
    SPEC_EDITOR_PUBLISH_STORAGE_DIR=/data/snapshots \
    SPEC_EDITOR_PRIORS_STORAGE_DIR=/data/priors \
    SPEC_EDITOR_FEEDBACK_STORAGE_DIR=/data/feedback

EXPOSE 8090

CMD ["python", "-m", "plugins.publish_cloud.server"]
