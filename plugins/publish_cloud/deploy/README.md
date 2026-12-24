# Publish Cloud Deployment Bundle (`publish.spec-editor.com`)

Runs the Hosted Publish Cloud Service (`plugins/publish_cloud/server.py`) with:
- Automatic HTTPS & WSS via Caddy (`publish.spec-editor.com`)
- Ephemeral Redis pub/sub for Figma-style live presence & cursors (`no persistence`)
- Persistent volume for sanitized snapshots with automatic hourly 7-day TTL cleanup

## Prerequisites
1. Point an `A` (and optional `AAAA`) DNS record for `publish.spec-editor.com` to your server's public IP.
2. Ensure ports `80` and `443` are open on the host.
3. Have Docker Engine + Docker Compose v2 installed.

## Deploy
```bash
cd plugins/publish_cloud/deploy
docker compose up -d --build
```

## Verify
```bash
curl -fsS https://publish.spec-editor.com/health
# {"status": "ok", "service": "publish_cloud", "base_url": "https://publish.spec-editor.com"}
```

## Endpoints
- `GET  /health` — service liveness
- `POST /api/v1/publish` (alias: `POST /publish`) — upload sanitized snapshot JSON
- `GET  /s/{snapshot_id}` — read-only HTML viewer (strict CSP + OpenGraph)
- `GET  /api/v1/snapshots/{snapshot_id}` — read-only snapshot JSON API
- `GET  /ws/rooms/{snapshot_id}` — ephemeral Figma-style presence, cursor, viewport & focus room
