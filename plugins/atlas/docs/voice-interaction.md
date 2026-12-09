# Local voice and contextual commands

The shared search/commands/transcript field supports push to talk, editable transcripts, short spoken summaries, and contextual follow-up questions. Voice and typed commands use the same navigation callbacks as the canvas. Canonical source files remain read-only.

## Try it

Start `npm run dev` and open localhost:5174. Run `npm run speech:setup` once from this repository to download the multilingual Whisper base model separately (148 MB). The setup script pins its upstream revision and verifies SHA-256 before activating the file; it also stores the model notice. The download is already installed on the development computer. No host restart is necessary after installing a model; use **Conversation → Check model** if the page was already open.

Hold the microphone button while talking, then release to transcribe and run the command. A focused button also supports holding Space or Enter. Escape, Stop, a cancelled pointer gesture, window blur, a hidden tab, opening the prepared-view dialog, or changing the active context cancels input. Releasing during the permission prompt cancels rather than recording after permission arrives. A late microphone stream is immediately stopped.

**Run** accepts typed or corrected transcripts without a model or microphone. **Conversation → Demo transcript** uses the same main field as an explicitly labeled deterministic input adapter; holding its button runs the configured text without requesting a microphone. This is useful for demonstrations and repeatable interaction testing.

Microphone capture requires a secure browser context: localhost or HTTPS. An HTTP LAN URL used on a tablet supports typed commands and demo input; microphone access needs HTTPS or a later native shell. Physical microphone/touch hardware and Safari/WebKit acceptance remain outstanding.

| Command | Behavior |
| --- | --- |
| `open DSC-029`, `select CA zero three zero` | Open a canonical element using normal navigation and the existing outside-slice guard. |
| `open User Scenarios`, `show ER model` | Open the matching methodology aspect; ER opens the actual Data Entities region. |
| `show links` | Inspect captured incoming/outgoing records for the selection. |
| `show code for this` | Offer directly linked implementation elements. No direct link does not prove a gap. |
| `show map`, `show coverage`, `show traces` | Change representation when the active prepared document supplies that capability. |
| `show WIP`, `show priorities`, `show gaps` | Present the supplied work document; no new analytics or rankings are inferred. |
| `next step`, `previous step` | Move through exact occurrences in the selected trace, including repeated/cyclic hops. |
| `use lens <name>`, `clear lens` | Use a declared lens independently of scope. |
| `show whole project`, `apply slice` | Explicitly change scope, preserving the route Back. |
| `back`, `close`, `read summary`, `stop speaking` | Navigate, close details, or control local narration. |
| `load scenario demo`, `load coverage demo` | Explicitly load a revision-bound, clearly labeled local fixture. |
| `first one`, `second one` | Answer one of the current visible follow-up choices. Stale choices cannot execute. |

English is the default command vocabulary. Russian recognition and commands are preserved through the `ru` locale, including back, links, code, priority and summary commands. Commands and number words use the active recognition language; regional language tags resolve to their base language. Unknown languages use the default command locale. Summaries and follow-up labels are currently English; supplied narration can contain other languages. Recognition quality of canonical identifiers and accents requires real-user evaluation.

## Add a command language

1. Add `src/voice/locales/<language>.ts` exporting a default object that `satisfies VoiceLocale` from `../locale`. Set its unique base language ID and display label. Only the existing default locale sets `default: true`.
2. Define phrases for every command kind, number-word expansion, and follow-up confirmation patterns. Patterns are anchored, case-insensitive Unicode regular expressions; the first capture is the requested element/aspect title or lens name. Match metadata supplies scope, representation, demo ID or hop offset. Include command examples for every kind, spoken-ID examples, and confirmation examples; tests load these data directly. See the existing locale modules for examples.
3. The registry discovers and registers the module automatically through `import.meta.glob`. The parser and language selector need no edits. Run `npm test` and `npm run check:public`; locale contract tests exercise every module.

Native text and language-specific test examples belong only under `src/voice/locales/`. Tests elsewhere import locale data. A new command vocabulary does not add recognition capability to a speech provider: its model and backend must independently support that language. The current host recognizer accepts English and Russian.

## Context and analytics boundary

Each turn captures the current source revision, selected canonical elements and exact relationship records, mapping IDs, trace/work IDs, trace-hop occurrence, scope definition, representation, and lens. The camera is independent: pan/zoom does not expire a follow-up. Selection, scope, lens, representation, or prepared-document replacement does. Ambiguous titles and code targets produce bounded choices rather than selecting an arbitrary result.

Successful local navigation anchors the next question to the resulting frame. Unknown or analytical questions produce an exportable `VoicePreparedRequest` with the utterance, language, exact context, and a previous-turn ID when that context is still current. No analytics transport or LLM is connected yet. A request never silently loads a demo or widens the slice. The user can explicitly choose a demo or export the request for a producer to answer with the existing prepared-view contract.

Prepared views can optionally supply `narration: {summary, followUps: [{id, question, utterance}]}`. Rust validates nonempty bounded text, unique question IDs, and at most eight questions. Producer utterances pass through the same command interpreter; they are not executable scripts. Earlier documents without narration remain valid.

Short summaries otherwise report captured structure and supplied conclusions. Demo status, trace completeness versus implementation coverage, evidence freshness, and supplied priority order remain explicit. Selecting a test record never becomes a claim that a test passed.

## Speech architecture

`SpeechInputPort` and `SpeechOutputPort` isolate speech providers from navigation. The browser uses an AudioWorklet to collect mono PCM only during an explicit hold, stops microphone tracks before transcription, resamples through OfflineAudioContext if necessary, and sends a bounded mono 16 kHz 16-bit WAV to the local Rust host. No browser-vendor recognition service is used.

`GET /api/speech/status` reports engine/model availability. `POST /api/speech/transcribe?language=en|ru` accepts at most one MB and 0.2–30 seconds of PCM. Malformed, silent, or unsupported recordings are rejected. The model context is loaded lazily and reused. Whisper runs on a blocking worker with one admitted job, at most four CPU threads, and a decoder abort callback after 25 seconds or handler cancellation. UI cancellation always discards late results; a disconnected HTTP request may leave its bounded native job running until completion/deadline. Audio is held in memory and never persisted or logged by the app.

The shared `viz-speech` crate uses `whisper-rs` 0.16.0 (Unlicense), bundled whisper.cpp/ggml (MIT), and `hound` 3.5.1 (Apache-2.0). CPU execution is the initial portability choice. CMake and a C++/Clang toolchain are needed to build the native dependency. There is no Python or FFmpeg runtime. Set both `VIZ_WHISPER_MODEL=/absolute/path/model.bin` and `VIZ_WHISPER_MODEL_SHA256=<trusted hash>` for an explicitly chosen compatible local model. The default base model also has its checksum verified before its first decode.

Embedded Atlas uses the separate `viz-speech` binary as a supervised service, with model verification/loading before it listens. It binds only `127.0.0.1`, needs no graph source or `viz-host`, and receives requests through the authenticated Spec Editor host proxy. SIGTERM/SIGINT cancels decoding and shuts it down cleanly. The standalone graph host mounts the same library/router and retains its optional lazy model loading. See [service setup and host integration](embedding/host-api.md#supervised-local-speech-service) for CLI/environment, health/readiness and measured performance.

Speech output uses the installed browser/OS SpeechSynthesis voices only when `localService` is true and the language matches. **Read summary** or an explicit `read summary` command starts it; automatic replies require opting into **Speak replies**. No local voice means a visible text fallback, with no silent remote fallback. Navigation, new input, Stop, and window blur stop output.

Primary references: [whisper-rs package metadata](https://crates.io/crates/whisper-rs/0.16.0), [whisper.cpp model download implementation](https://github.com/ggml-org/whisper.cpp/blob/master/models/download-ggml-model.sh), [pinned model repository](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1), [Whisper model license](local-speech-model-LICENSE.txt), and [Web Speech API specification](https://webaudio.github.io/web-speech-api/).

## Verification

`npm run test:speech` synthesizes “Show priorities” on macOS and sends an actual WAV through the local Rust engine, checking its audio bounds and admission limit too. On other platforms provide a mono 16 kHz PCM WAV path: `npm run test:speech -- /path/command.wav`. `cargo build --release -p viz-speech` followed by `npm run test:speech:service` additionally starts the separate service, checks stalled uploads, samples memory and verifies SIGTERM while idle and decoding. The M1 Max release run took 532 ms to verify/load the model before readiness and 387–526 ms to recognize the phrase afterward. These are single-machine smoke observations, not a latency guarantee or microphone-quality benchmark; see [exact results and scope](embedding/host-api.md#service-checks-and-measured-resources).

Unit and browser journeys cover supported/ambiguous/analytical commands, scope preservation, occurrence-aware trace navigation, stale follow-up rejection, producer-request export, hold/release/cancel, permission races, late transcription cancellation, audio-track cleanup, and local-only output. Hardware boundaries are injected for deterministic browser cancellation checks; the separate real-model smoke checks the actual recognizer. Neither replaces physical-device and real-microphone acceptance.

`npm run test:speech:browser -- /path/priorities.wav` additionally exercises the real browser AudioWorklet, recording, WAV upload, local recognition, and resulting navigation using a synthetic microphone WAV saying “Show priorities”. Chromium is explicitly configured to use the file instead of a physical microphone. This production journey passes on the development machine.

Embedded Atlas additionally supports host-configured browser Whisper and host/cloud recognizer ports. See [the embedding speech contract](embedding/host-api.md) for settings, runtime/model provisioning and measured browser latency.
