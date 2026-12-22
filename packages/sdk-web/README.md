# @spec-editor/sdk-web

Framework-agnostic, dependency-free MIT-licensed web feedback widget SDK for Spec-Editor.

## Capture Modes

- **Local capture mode** (`captureMode: "local"`): captures UI feedback payloads locally in the browser (invoking `onLocalCapture` when provided) without requiring a remote server or auth token.
- **Webhook capture mode** (`captureMode: "webhook"`, default when `endpoint` is set): posts structured JSON capture payloads to the configured webhook `endpoint` (with optional bearer `token` and HMAC `secret`).

## License

MIT — see [LICENSE](./LICENSE).
