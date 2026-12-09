# Implementation as a code map

The first atlas grouped Implementation by ontology hierarchy and ID ranges. That exposed knowledge records but omitted their code locations. Implementation now uses declared repository paths to build directories and files, with knowledge elements inside each file. Directory names and file basenames come from those paths, while symbols keep their canonical titles and IDs.

## Evidence and source boundaries

The Rust projection reads explicit `file_path`, `source_file`, `code_path`, `file`, `files`, and `code_locations` declarations, structured provenance, and body lines beginning `Provenance:`. It retains supplied line/range information and origin. An explicit `(inferred)` qualifier stays marked as inferred. Arbitrary mentions, acceptance commands, and filenames guessed from titles do not create a binding. Paths outside the captured project and parent traversal are excluded from this repository presentation.

The native source adapter checks each distinct declared path's file presence at startup. **Present**, **missing**, and **unverified** are separate states. Missing declarations remain navigable as knowledge records and display a missing-file label. Permission or other I/O uncertainty stays unverified. This check does not validate symbols, line ranges, revision correspondence, or implementation coverage.

File presence is checkout evidence captured separately from the Markdown fingerprint. Code can change independently of the knowledge graph. Restart the host to refresh both; no atomic graph/code transaction or live code map is claimed.

## Grouping and identity

Directories use UML package notation; files use artifact notation. Their membership is a presentation reference, separate from logical ontology ownership. A code record can declare several files and appear in each. Visual occurrences have separate IDs; selection and link navigation continue to use one canonical element ID. Search chooses a deterministic primary occurrence. Opening a symbol through a particular file retains that occurrence, and Back restores its context.

Folder/file counts measure element references; the aspect total measures canonical elements. Repeated appearances therefore do not inflate the project element count. A file and folder explorer in the inspector complements semantic zoom on the canvas. Selecting a record shows its code locations separately from the Markdown specification-record path.

Implementation also contains tests, requested changes, and runtime/deployment records. Records without declared paths stay in **Tests without a code location**, the requested-change group, **Runtime & deployment**, or **Code without a declared location**. These groups are explicit rather than guessed code folders. A declared `change_request` attribute supplies the `spec::changeRequest` artifact stereotype.

This is the modeled code map, not a complete repository file explorer. Unmodeled files and symbol extraction require a future code-index capability. In the recorded capture, 63 of 174 implementation elements declare locations across 48 files; 35 files are present and 13 are missing from the checkout. The other 111 records retain labeled locations in the aspect. See the [application preview](screenshots/implementation-files.png).

Boundary tests cover ranges, multiple files, inferred references, rejected external paths, file-presence states, canonical multi-file selection, and fallback groups. Real-data browser journeys explore `packages/frontend/nginx.conf`, follow `CA-010`, retain `AE-009` in its second file, and navigate a missing file's knowledge records.
