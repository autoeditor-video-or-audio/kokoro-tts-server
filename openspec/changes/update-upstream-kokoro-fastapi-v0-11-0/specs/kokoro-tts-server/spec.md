## MODIFIED Requirements

### Requirement: Inference Surface Inherited Verbatim
The fork SHALL serve every OpenAI-compatible route the upstream
`remsky/Kokoro-FastAPI` server exposes at release `v0.11.0`, with no
signature change.

#### Scenario: Upstream base release
- **WHEN** an operator inspects the fork's git history
- **THEN** upstream tag `v0.11.0` MUST be an ancestor of the fork's
  default branch
- **AND** `NOTICE-fork.md` MUST name `v0.11.0` as the upstream base

#### Scenario: Speech synthesis route
- **WHEN** the client posts `POST /v1/audio/speech` with body
  `{model, input, voice, response_format?, speed?}` (including
  blend expressions in the `voice` field)
- **THEN** the server MUST behave identically to the upstream
  `remsky/Kokoro-FastAPI` `v0.11.0` release of that route, including
  its input-length, pause and `volume_multiplier` limits

#### Scenario: Voice list route
- **WHEN** the client `GET`s `/v1/audio/voices`
- **THEN** the response MUST include every `.pt` file under
  `Settings.voices_dir` (default `/app/api/src/voices/v1_0/`)

#### Scenario: Voice combine route returns blob
- **WHEN** the client posts `POST /v1/audio/voices/combine` with a
  body of `Union[str, list[str]]`, including the weighted syntax
  `"voice1(2)+voice2(1)"`
- **THEN** the server MUST stream the combined voicepack `.pt` back
  as a `FileResponse` (upstream contract, preserved verbatim) with
  HTTP 200 — the fork enables the upstream permission gate by default
  so the route no longer 403s

#### Scenario: Persisted weighted blend via fork-only save route
- **WHEN** the client posts
  `POST /v1/voices/save-combined` with body
  `{"voices": ["pf_dora(0.7)", "pm_alex(0.3)"], "name": "my_blend", "overwrite": false}`
- **THEN** the server MUST parse each entry as `<name>` or
  `<name>(<weight>)` (bare names default to weight 1.0), normalise
  the weights to sum 1.0, and compute the weighted-sum tensor of
  the loaded voicepacks
- **AND** persist the resulting tensor as `<voices_dir>/<name>.pt`
- **AND** flush the voice-manager cache so a follow-up
  `GET /v1/audio/voices` lists the new voicepack
- **AND** return `{"name": "<name>", "path": "<absolute>", "base_voices": [...]}`
- **AND** reject `weight_sum == 0` with HTTP 400 and unknown base
  voices with HTTP 400

#### Scenario: Websocket speech routes
- **WHEN** a client connects to an upstream websocket speech route such
  as `/v1/realtime`
- **THEN** the server MUST behave identically to upstream `v0.11.0`

#### Scenario: Input with nothing to speak
- **WHEN** the client posts `POST /v1/audio/speech` with input that has
  no speakable content
- **THEN** the server MUST return the upstream default of a short
  silence, controlled by `UNSPOKEN_INPUT_PAUSE_S`

## ADDED Requirements

### Requirement: API Key Check Covers Fork Routes
The fork SHALL apply the upstream `API_KEYS` check to every fork-only
route under `/v1/voices/`, with the same accepted headers and the same
error body as the upstream routes.

#### Scenario: Key required when configured
- **WHEN** `API_KEYS` holds at least one key and a client calls
  `save-combined`, `sync-from-minio` or `reload` without a valid key
- **THEN** the server MUST answer HTTP 401 to a well-formed request
- **AND** MUST NOT run the operation, whatever the request body

#### Scenario: Valid key accepted
- **WHEN** `API_KEYS` holds a key and the client sends it as
  `Authorization: Bearer`, `xi-api-key` or `X-API-Key`
- **THEN** the route MUST behave as it does without the check

#### Scenario: Open by default
- **WHEN** `API_KEYS` is not set
- **THEN** the fork routes MUST NOT require a key

### Requirement: MinIO Sync Does Not Block The Server
`POST /v1/voices/sync-from-minio` SHALL leave the server able to answer
other requests while voicepacks are being downloaded, and SHALL run at
most one sync at a time.

#### Scenario: Other requests during a slow sync
- **WHEN** a sync is waiting for MinIO and a client calls `GET /health`
- **THEN** the server MUST answer without waiting for the sync to finish

#### Scenario: Two syncs at once
- **WHEN** a second sync is requested while one is running
- **THEN** the second MUST start only after the first one ends

### Requirement: Upstream Settings Reach The Container
Both fork prod compose files SHALL pass the upstream settings documented
in `.env.example` to the container, with upstream's defaults.

#### Scenario: Setting written in the env file
- **WHEN** the operator writes `API_KEYS` in `.env` and starts the service
  with the fork compose file
- **THEN** the server MUST enforce that key

#### Scenario: Setting left out
- **WHEN** the env file has none of these settings
- **THEN** the server MUST start and use upstream's default values
