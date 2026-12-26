# kokoro-tts-server — Spec delta (CPU flavour)

## RENAMED Requirements

- FROM: `### Requirement: Single-Flavour GHCR Image`
- TO: `### Requirement: GPU And CPU Images`
- FROM: `### Requirement: GPU-Only Deployment with NVIDIA Runtime`
- TO: `### Requirement: NVIDIA Runtime In The GPU Compose File`

## MODIFIED Requirements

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
