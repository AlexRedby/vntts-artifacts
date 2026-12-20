# Changelog

## [0.7.5] - 2026-12-20

### Added

- `VoiceGenerationQueue.from_bytes(path, payload)` parses caller-owned UTF-8
  queue bytes with the same validation as the file reader. The resolved path
  identifies the source queue.

## [0.7.4] - 2026-10-09

### Added

- PCM16 mono WAV readers accept caller-owned binary streams alongside paths,
  allowing consumers to decode the exact bytes whose checksum they verified.
  Borrowed streams stay open and are read from their current position; existing
  path inputs, WAV validation and sample metadata are unchanged.

## [0.7.3] - 2026-10-06

### Fixed

- Build metadata uses the standard SPDX MIT license expression with a compatible
  setuptools minimum, preserving the included license file.
- All six artifact readers require actual integer schema versions, rejecting
  floats and booleans while preserving unversioned voice-manifest legacy reads
  and integer game-pack versions 1 and 2. Wire versions and public APIs are unchanged.
- PCM16 WAV validation rejects incomplete samples and inconsistent byte rates;
  generic file operations use the typed durable-file contracts.

## [0.7.2] - 2026-08-30

### Added

- Voice-generation queue schema v1 now accepts an `available` source-audio
  record only when its preserved `source_audio_completeness` is exactly
  `partial` and its action is `generate`. This additive exception represents
  the complete displayed-text continuation after a shorter original-game cue;
  full, unknown and unclassified available audio remain excluded.

## [0.7.1] - 2026-08-29

Safety patch for live-sequence graph validation. Wire schemas and public APIs
remain unchanged.

### Fixed

- Unguarded-cycle detection now traverses runtime-transparent `passive`
  transitions as well as `automatic` events. A producer can no longer publish
  an automatic loop hidden behind passive transitions that require no user
  action.

## [0.7.0] - 2026-08-29

New sequence-first runtime contract and an intentionally versioned game-pack
component boundary.

### Added

- `vntts.live-sequence-plan` schema version 1 reader and writer with exact
  story-index SHA-256 binding, source-extract provenance, typed event graphs,
  explicit chapter entries and strict speech-line identity validation.
- Optional `live_sequence_plan` component in `vntts.game-pack` schema version
  2. Its artifact binding and nested story-index relationship are both checked
  before a consumer receives the path.

### Compatibility and safety

- The game-pack loader accepts immutable schema versions 1 and 2. Schema v1
  keeps its original component set and rejects a v2 sequence component; the
  writer emits only schema v2.
- Sequence validation rejects missing or cross-chapter successors, unreachable
  events, duplicate line bindings, unsupported controls, invalid terminal or
  manual boundaries and unguarded automatic cycles. Candidate plans are fully
  validated before atomic publication.

## [0.6.2] - 2026-08-26

Additive patch release for lossless generated-audio authoring and stricter
local-artifact containment. Existing wire schema versions remain unchanged.

### Added

- Lossless `GeneratedAudioDocument` and `GeneratedAudioRecord` APIs that retain
  complete metadata, common synthesis provenance, and all per-entry producer
  extensions while keeping generated-audio wire schema version 1 and the
  existing lightweight index API unchanged.

### Validation and safety

- The shared mono PCM16 WAV writer now rejects multi-dimensional audio,
  non-finite samples, non-float sample arrays, and invalid sample rates instead
  of silently flattening channels or coercing malformed inputs.
- Standalone voice and generated-audio manifests now require safe POSIX-relative
  artifact paths and reject symlinked references before exposing local files to
  consumers.

## [0.6.1] - 2026-08-16

Additive patch release for lossless, collection-driven story authoring. The
story-index wire contract remains schema version 1.

### Added

- Lossless `StoryIndexDocument`, `StoryIndexRecord`, and
  `StoryIndexCollection` APIs for collection-driven authoring. They preserve
  producer metadata and complete line records while validating common voice,
  context, and source-audio fields without changing story-index wire schema 1.
- Canonical story source-audio policy for queue builders: absent audio is
  generated, unavailable audio preserves source preference, available audio is
  excluded, and unknown audio requires an explicit resolve-or-review action.

## [0.6.0] - 2026-08-16

Immutable `vntts-artifacts` release containing the complete game-pack and
voice-generation-queue contracts.

### Added

- Complete `vntts.game-pack` schema version 1 reader and writer with typed,
  resolved artifact bindings.
- `vntts.voice-generation-queue` schema version 1 constants, typed reader and
  writer, stable queue identity, and source-audio action validation.
- Story-index collection metadata and canonical source-audio fields with legacy
  extractor mappings.
- Synthetic extraction-to-consumption compatibility coverage and a documented
  producer/consumer compatibility matrix.

### Validation and safety

- Game packs validate the story index, voice manifest, all referenced voice
  WAVs, the optional generated-audio manifest, and every generated WAV before
  exposing paths to consumers.
- Game-pack bindings reject missing, modified, absolute, path-traversing,
  duplicate, referenced-but-undeclared, and declared-but-unreferenced files.
- Voice-generation queues validate exact text SHA-256, deterministic queue IDs,
  source-audio status/action pairs, summary counts, and untrusted provenance
  field types while preserving producer extensions.

### Adoption

- The published annotated `v0.6.0` tag resolves to release commit
  `9898f229673b99ed77a718b18fb3247d7f1c5fcf`.
- `reverse1999-extractor` adoption commit `36c3002` pins `v0.6.0` and passed its
  160-test suite.
- VNTTS adoption commit `67e7ef9` pins `v0.6.0` and passed its 589-test suite.
