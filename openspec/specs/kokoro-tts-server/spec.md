# kokoro-tts-server Specification

## Purpose
TBD - created by archiving change add-kokoro-tts-server. Update Purpose after archive.
## Requirements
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

### Requirement: Allow-Local-Voice-Saving Default Enabled
The fork SHALL flip the default of `Settings.allow_local_voice_saving`
to `True` via environment variable so the published image works
out of the box for the nifty-star clone-and-blend workflow.

#### Scenario: Default container env
- **WHEN** the container starts without any operator override
- **THEN** `Settings.allow_local_voice_saving` MUST evaluate to
  `True`
- **AND** `POST /v1/audio/voices/combine` MUST return 200 instead of
  HTTP 403 `Local voice saving is disabled`

### Requirement: MinIO Voicepack Sync
The fork SHALL expose `POST /v1/voices/sync-from-minio` to pull
voicepacks produced by the sibling `tts-trainer` service into the
inference container's voice directory.

#### Scenario: Sync pulls new voicepacks
- **WHEN** the client posts `POST /v1/voices/sync-from-minio`
- **THEN** the server MUST list every object under
  `s3://${MINIO_BUCKET}/voicepacks/` (default bucket `tts-training`)
- **AND** download each `*.pt` whose local sha256 differs from the
  MinIO etag into `Settings.voices_dir`
- **AND** respond with
  `{"synced":[<voicepack_names>], "skipped":[<voicepack_names>]}`

#### Scenario: Reload after sync
- **WHEN** the client posts `POST /v1/voices/reload`
- **THEN** the upstream voice-manager cache MUST be cleared so the
  next `GET /v1/audio/voices` enumerates the directory fresh from
  disk (any voicepacks added since startup become visible)

#### Scenario: Optional startup sync
- **WHEN** the container starts with env `KOKORO_SYNC_ON_START=1`
- **THEN** the lifespan hook MUST run the sync routine once before
  serving the first request
- **AND** any sync error MUST NOT block startup (log + continue)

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

### Requirement: No Client Stops The Others
On a CPU the server SHALL speak the waiting sentences one at a time, in order of
arrival. On a GPU it SHALL speak them in groups: the sentence that waits the
longest is always in the next group, and the others may go before sentences that
arrived earlier. The server SHALL NOT let a client that reads slowly keep the
others waiting.

#### Scenario: Clients that stop reading
- **WHEN** more clients than the old limit of four ask for a long audio and
  stop reading it
- **THEN** an ordinary speech request from another client MUST still be
  answered

#### Scenario: Long text and short text together
- **WHEN** a short request arrives while a long text is being spoken
- **THEN** the short one MUST wait at most for the sentences already in the
  queue, not for the end of the long text

#### Scenario: Client that leaves the queue
- **WHEN** a client leaves before its next sentence starts
- **THEN** that sentence MUST NOT be generated, with `stream` true or false,
  also when others that waited with it are

### Requirement: Event Loop Stays Free
Audio encoding, `POST /dev/phonemize` and `POST /dev/generate_from_phonemes`
SHALL NOT keep the server from answering other requests.

#### Scenario: Health check during the work
- **WHEN** one of them is working and a client calls `GET /health`
- **THEN** the server MUST answer without waiting for it to finish

#### Scenario: Client that leaves during an encoding
- **WHEN** the client leaves while its audio is being encoded
- **THEN** the encoder MUST be closed, and only after that encoding ends,
  in every format, with `stream` true or false, with or without a download
  link

### Requirement: Answer Starts With The First Audio
The speech routes SHALL send the status line only when there is audio to
send, or when the request fails.

#### Scenario: Failure before any audio
- **WHEN** the generation fails before the first audio
- **THEN** the server MUST answer `500`, not a `200` that is cut short

### Requirement: Phoneme Routes Do Not Accumulate Memory
`POST /dev/phonemize` SHALL load each language at most once and SHALL keep
the inputs, outputs, errors and key check of the upstream route.

#### Scenario: Repeated calls
- **WHEN** many calls use the same language, the first ones at the same time
- **THEN** the server MUST create one pipeline for that language
- **AND** the phonemes MUST be the same as with one call at a time

#### Scenario: Key required
- **WHEN** `API_KEYS` is set and the call has no valid key
- **THEN** the server MUST answer `401`

### Requirement: Limit Of Speech Requests
The server SHALL accept at most `MAX_ACTIVE_SPEECH_REQUESTS` speech requests
at once over HTTP. A request counts while it waits for the server or uses
it, not while it is being uploaded or its audio is being sent. A request
without a valid key does not count.

#### Scenario: Server full
- **WHEN** a speech request arrives and the limit is reached
- **THEN** the server MUST answer `503` with a `Retry-After` header, before
  any work starts
- **AND** `GET /health` and the voice list MUST still be answered

#### Scenario: Place given back
- **WHEN** an accepted request ends, fails or loses its client
- **THEN** the server MUST accept a new one in its place

#### Scenario: Clients that stop reading
- **WHEN** as many clients as the limit stop reading their audio
- **THEN** the server MUST still accept a new request

#### Scenario: Limit turned off
- **WHEN** `MAX_ACTIVE_SPEECH_REQUESTS` is `0`
- **THEN** the server MUST accept every request

### Requirement: Several Instances Behind One Address
The repository SHALL provide a compose file that runs any number of
instances, on GPU or on CPU, behind the port used by a single one.

#### Scenario: More instances
- **WHEN** the operator raises the number of instances
- **THEN** the new ones MUST receive requests, with no restart of the
  balancer

#### Scenario: Different load
- **WHEN** one instance has more requests under way than another
- **THEN** a new request MUST go to the other one

#### Scenario: Instance removed in order
- **WHEN** an instance is stopped under load
- **THEN** no request MUST fail, provided that its answers end within the
  60 seconds given to it

#### Scenario: Instance lost
- **WHEN** an instance dies under load
- **THEN** requests of up to 64 KB whose answer had not started MUST be
  answered by another one

#### Scenario: All instances full
- **WHEN** every instance is at its limit
- **THEN** the balancer MUST answer `503` with `Retry-After` after a short
  wait

### Requirement: Instances Share Voices And Downloads
Instances that share the voices folder and the temporary folder SHALL give
the same answers.

#### Scenario: Voice saved through one instance
- **WHEN** a voice is saved, or replaced under the same name
- **THEN** every instance MUST speak the new one on its next use

#### Scenario: Voice being saved
- **WHEN** a voice is being written
- **THEN** no instance MUST see it half written

#### Scenario: Download link
- **WHEN** a client follows a download link
- **THEN** any instance MUST be able to answer it

### Requirement: Registry Keeps Three Versions
The pipeline SHALL keep the current version and the two before it, GPU and
CPU, and delete older ones.

#### Scenario: New release
- **WHEN** a release is published
- **THEN** every package entry of the three newest versions MUST stay, however
  many entries an image takes
- **AND** every entry of older versions MUST be deleted

### Requirement: GPU And CPU Images
The fork SHALL publish `:gpu` AND `:cpu` image flavours per release
tag, so operators can choose between a CUDA host and a slim Python
CPU host without changing the API contract.

#### Scenario: CI publish on release
- **WHEN** the CI release job promotes a new semantic-release tag
  `vX.Y.Z`
- **THEN** GHCR MUST receive both
  `ghcr.io/autoeditor-video-or-audio/kokoro-tts-server:vX.Y.Z-gpu`
  AND `:vX.Y.Z-cpu`, plus the rolling `:latest-gpu` and `:latest-cpu`
  pointers
- **AND** no `:gpu-flash` flavour MUST be published (Kokoro inference
  does not benefit from flash-attn)

#### Scenario: Cleanup preserves latest tag
- **WHEN** the `cleanup_ghcr` job runs after a release
- **THEN** it MUST preserve `latest-gpu` AND `latest-cpu`, with the
  versions that "Registry Keeps Three Versions" asks for

#### Scenario: CPU compose file pairs with `latest-cpu`
- **WHEN** the operator runs
  `docker compose --env-file .env -f docker-compose.cpu.prod.yml up -d`
  on a non-NVIDIA host
- **THEN** the compose definition MUST default
  `KOKORO_IMAGE_TAG=latest-cpu`, omit the `runtime: nvidia` and the
  `deploy.resources.reservations.devices` block, and still expose
  host port 8880 so vibetalker's `/api/tts/*` proxy works without
  edits

#### Scenario: HTTP contract is identical across flavours
- **WHEN** the client posts the same request to `/v1/audio/speech`,
  `/v1/audio/voices`, `/v1/audio/voices/combine`, `/v1/voices/save-combined`,
  or `/v1/voices/sync-from-minio` against the `-gpu` and `-cpu`
  containers
- **THEN** both MUST return the same status code and an equivalent
  response body (audio bytes MAY differ due to device arithmetic, and
  the length by a few milliseconds, as it does between two answers of
  the same container, but the format MUST match)

### Requirement: NVIDIA Runtime In The GPU Compose File
The compose file for GPU hosts SHALL request a single nvidia GPU.

#### Scenario: docker-compose targets nvidia
- **WHEN** the operator runs
  `docker compose --env-file .env -f docker-compose.gpu.prod.yml up -d`
- **THEN** the compose definition MUST request a single nvidia GPU
  via `deploy.resources.reservations.devices` and export
  `NVIDIA_VISIBLE_DEVICES=all` plus
  `NVIDIA_DRIVER_CAPABILITIES=compute,utility`
- **AND** the host port MUST default to `8880` so vibetalker's
  `/api/tts/*` proxy keeps working without an env edit

### Requirement: Model Work Is Not Repeated
The server SHALL prepare the weights of the model once per load, and SHALL
compute the sound generator without changing what is heard.

#### Scenario: Same audio
- **WHEN** the same phonemes, voice, speed and random noise go through the
  model of the fork and the original one
- **THEN** both MUST give the same number of samples
- **AND** the difference MUST be at least 60 dB below the audio

#### Scenario: Model loaded again
- **WHEN** the model is unloaded and loaded again
- **THEN** its weights MUST be prepared before the next sentence

#### Scenario: Layer changed by an update
- **WHEN** the installed `kokoro` package has different code in a layer that
  the fork replaces
- **THEN** the server MUST NOT start, and the error MUST name that layer

### Requirement: Waiting Sentences Are Spoken Together
On a GPU the server SHALL speak sentences that are already waiting together, up
to 8 of similar length, without changing what is heard and without holding a
sentence back to form a group.

#### Scenario: Sentence that is alone
- **WHEN** a sentence arrives and the model is free
- **THEN** the server MUST speak it at once

#### Scenario: Same audio in a group
- **WHEN** sentences of different lengths, voices and speeds are spoken in one
  group
- **THEN** each one MUST have the same number of samples as when spoken alone
- **AND** word times MUST be the same

#### Scenario: Group that does not fit in the memory of the card
- **WHEN** a group fails for lack of memory
- **THEN** its sentences MUST be spoken one at a time, and every request
  answered

#### Scenario: Sentence that causes an error
- **WHEN** one sentence of a group causes an error
- **THEN** only its request MUST fail, and the server MUST answer the next ones
- **AND** audio of that request made before the error MUST still be delivered

