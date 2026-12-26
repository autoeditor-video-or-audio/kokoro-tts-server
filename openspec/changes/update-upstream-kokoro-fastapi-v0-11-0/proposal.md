# Update the fork to upstream remsky/Kokoro-FastAPI v0.11.0

## Why

The fork is based on upstream `v0.9.0`. Upstream has since released
`v0.9.1`, `v0.9.2`, `v0.10.0` and `v0.11.0` (107 commits). The fork is
missing Brazilian Portuguese text normalization, concurrency and
out-of-memory fixes, correct WAV headers, dependency security bumps,
websocket routes and optional API keys. Tracked in issue #3.

## What Changes

- Merge upstream tag `v0.11.0` with a merge commit. `api/src/` stays
  unpatched.
- Resolve the two known conflicts: keep the fork's
  `.github/workflows/ci.yml`, and keep `test_client_image.yml` deleted.
- Port the one change upstream made to `docker/cpu/Dockerfile.optimized`
  (jemalloc preload) to `Dockerfile.cpu`. The GPU file did not change
  upstream.
- Apply the upstream API key check to the fork-only `/v1/voices/*`
  routes. Upstream attaches it router by router, so the fork router would
  stay open when `API_KEYS` is set.
- Pass the new operator settings through both fork compose files, whose
  `environment` list is fixed: `API_KEYS`, `SPEED_MODE`,
  `NORMALIZE_AUDIO`, `UNSPOKEN_INPUT_PAUSE_S`, `ENABLE_WEBSOCKET_TTS` and
  `MAX_REQUEST_BODY_MB`. Defaults equal upstream's.
- Run the MinIO sync route off the event loop. Upstream v0.9.2 keeps the
  server responsive during generation, and this call would still freeze it.
- Document the new base version and settings.

## Impact

- Affected specs: `kokoro-tts-server`. MODIFIED `Inference Surface
  Inherited Verbatim`; ADDED `API Key Check Covers Fork Routes`,
  `MinIO Sync Does Not Block The Server` and `Upstream Settings Reach The
  Container`.
- Affected code: everything under upstream ownership, plus
  `server_addons/main.py`, `server_addons/tests/`, `Dockerfile.gpu`,
  `Dockerfile.cpu`, both prod compose files, `.env.example`,
  `docs/generation-parameters.md`, `NOTICE-fork.md` and `README-fork.md`.
- The same text can produce different audio, because the Portuguese
  normalizer is new. Input with nothing to speak returns 0.3 s of silence.
- Known defects of the fork routes (stale voice cache on reload, same-size
  files skipped by the sync, hyphenated names) are not addressed here.
