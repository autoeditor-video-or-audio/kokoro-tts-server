# Fork notice

`autoeditor-video-or-audio/kokoro-tts-server` is a fork of
[`remsky/Kokoro-FastAPI`](https://github.com/remsky/Kokoro-FastAPI)
(Apache License 2.0), based on upstream release **`v0.11.0`**. Upstream's
`api/src/` Python package is shipped verbatim; this fork adds:

- `server_addons/` — extra FastAPI router mounted on top of the
  upstream `app`. Provides:
    - `POST /v1/voices/save-combined` — persist a weighted blend of
      base voicepacks as a new `.pt` under `Settings.voices_dir`.
      Each entry in `voices[]` is `<name>` (default weight 1.0) or
      `<name>(<weight>)`; weights are normalised to sum 1.0 before
      the tensor blend. Reuses the upstream `VoiceManager.load_voice`
      to fetch base tensors.
    - `POST /v1/voices/sync-from-minio` — pull every `*.pt` under
      `s3://${MINIO_BUCKET}/voicepacks/` into the local `voices_dir`
      (idempotent: sha256-compared against MinIO etag).
    - `POST /v1/voices/reload` — flush the upstream `VoiceManager`
      cache so a fresh `GET /v1/audio/voices` re-scans the directory.
    - Lifespan hook running an initial sync when
      `KOKORO_SYNC_ON_START=1`.
    - The upstream `API_KEYS` check on the three routes above, because
      upstream attaches it router by router.
    - `engine.py` — replaces a few upstream functions when the fork
      starts, so that no request stops the others: one queue for the
      model, encoding and phonemes outside the event loop, one pipeline
      per language for `POST /dev/phonemize`, and voices replaced on disk
      loaded again. On a GPU it also turns off the memory check that
      upstream makes before each sentence, which would stop the server
      until the group ends: the queue frees the memory when it is short.
    - `batch.py` — speaks several sentences in one pass of the model, on a
      GPU. It computes by itself what the installed `kokoro` package only
      does for one sentence, and replaces nothing in it.
    - `model.py` — replaces one layer of the installed `kokoro` package
      with the same maths in fewer steps, and builds the weights once per
      load.
    - `limits.py` — `503` above `MAX_ACTIVE_SPEECH_REQUESTS`, and the end
      of a request whose client left. The status line waits for the
      first audio.
- `Dockerfile.gpu` and `Dockerfile.cpu` — mirror the upstream
  `docker/gpu/Dockerfile.optimized` / `docker/cpu/Dockerfile.optimized`
  multi-stage builds line for line (`uv sync --frozen`, Python 3.12),
  install the `minio` SDK, copy `server_addons/`, stage the baked
  voicepacks at `/app/voices-baked/` so a runtime bind mount on
  `voices_dir` doesn't mask them, and rewrite the container
  entrypoint to (1) seed the mounted `voices_dir` from the baked
  staging dir, (2) preserve upstream's optional model download, and
  (3) launch `server_addons.main:app`, honouring `HOST`/`PORT`. Both flavours set
  `ALLOW_LOCAL_VOICE_SAVING=true` as the new default via `ENV`.
- `docker-compose.gpu.prod.yml` / `docker-compose.cpu.prod.yml`,
  `helm/`, `k8s/`, `.env.example` — operational manifests matching
  the nifty-star sibling-fork pattern. The shared `.env.example`
  documents the `KOKORO_IMAGE_TAG=latest-{gpu,cpu}` switch.
- `docker-compose.cluster.yml` and `balancer/haproxy.cfg` — several
  instances behind one port, as an addition to either prod compose file.
- `.github/workflows/ci.yml` — semantic-release + a dual matrix that
  publishes `ghcr.io/autoeditor-video-or-audio/kokoro-tts-server:vX.Y.Z-gpu`
  AND `:vX.Y.Z-cpu` (plus the rolling `:latest-gpu` / `:latest-cpu`
  pointers). The cleanup job preserves both `latest-` tags while
  trimming old pinned versions.
- `openspec/changes/2026-05-14-add-kokoro-tts-server/` (archived) and
  `openspec/specs/kokoro-tts-server/spec.md` — strict-validated
  capability spec documenting every delta above.

Upstream `api/src/` is never patched in place. Pydantic-settings reads
the new `ALLOW_LOCAL_VOICE_SAVING=true` env default. Rebases against
`remsky/Kokoro-FastAPI` only need to verify that `api.src.main:app`
still exists as an importable FastAPI instance and that
`VoiceManager.load_voice(name)` still expects a bare voicepack name. The
functions replaced by `server_addons/engine.py` must also be compared with
the new release; the server refuses to start when one of them is gone. It
also refuses when a `kokoro` update changes one of the parts that
`server_addons/model.py` and `server_addons/batch.py` were written for:
compare them, adapt both modules and their tests, and only then update the
hashes in `model.py`.

Apache 2.0 is preserved in `LICENSE`.
