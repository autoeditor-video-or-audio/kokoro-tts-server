# kokoro-tts-server (fork)

Drop-in replacement for `remsky/Kokoro-FastAPI` (based on upstream
`v0.11.0`) with three operational deltas that the nifty-star sequencer
needs:

1. **`ALLOW_LOCAL_VOICE_SAVING=true` is the new default**, so
   `POST /v1/audio/voices/combine` actually returns 200 + the blended
   `.pt` blob instead of HTTP 403 `permission_denied`.
2. **`POST /v1/voices/save-combined`** — fork-only route that takes
   `{voices, name, overwrite}`, blends the base voicepacks with caller-
   supplied weights, and persists the resulting tensor as
   `<voices_dir>/<name>.pt`. The new voicepack is immediately visible
   in `GET /v1/audio/voices` and survives container restarts.
   Each `voices[]` entry is either `<bare_name>` (weight 1.0) or
   `<bare_name>(<weight>)`; weights are normalised to sum 1.0 before
   the tensor blend.
3. **`POST /v1/voices/sync-from-minio`** pulls every `*.pt` under
   `s3://${MINIO_BUCKET}/voicepacks/` into the local
   `/app/api/src/voices/v1_0/` folder and rebuilds the upstream voice
   cache. `POST /v1/voices/reload` rebuilds the cache without a
   sync. A lifespan hook runs an initial sync if
   `KOKORO_SYNC_ON_START=1`.

When `API_KEYS` is set, the fork routes require a key just like the
upstream ones (`Authorization: Bearer`, `xi-api-key` or `X-API-Key`).

Everything else is upstream: `/v1/audio/speech`, `/v1/audio/voices`,
`/v1/audio/voices/combine`, `/v1/models`, etc. Upstream `api/src/` is
never patched — the additions live in `server_addons/` and `ENV`.

## Many requests at once

The fork changes how requests share the server. Voices, audio and the
routes are the same as upstream.

- One queue for the model, sentence by sentence. A long text does not shut
  the others out, and a client that reads slowly holds nobody back. A CPU
  speaks in order of arrival. A GPU speaks the ones that wait in groups, and
  whoever waited the longest is always in the next one.
- Encoding and `/dev/phonemize` do not stop other requests, `/health`
  included.
- When a client leaves, its waiting sentences are not generated.
- Above `MAX_ACTIVE_SPEECH_REQUESTS` (default 48, `0` for no limit) the
  answer is `503` with `Retry-After`. Callers should wait that long, or use
  another server. The websocket routes are not counted.
- A failure before the first audio is a `500`. Upstream answers `200` and
  cuts the connection.

Measured on an RTX 4080 against `v0.7.0`:

| Situation | `v0.7.0` | Now |
|---|---|---|
| 8 short requests at once | 10.5 per second, median 0.76 s | 11.7 per second, median 0.65 s |
| 32 short requests at once | 10.3 per second, median 3.1 s | 12.7 per second, median 2.4 s |
| Speech while 3 clients use the phoneme routes, median | 2.2 s | 0.25 s |
| `/health` in the same run, median | 323 ms | 2 ms |
| Memory growth in the same run | 2.4 MB per request | none |
| Short request while others stopped reading | no answer in 20 s, with 4 of them | 0.6 s, with 8 of them |

## Less work per sentence

The fork runs the same model with less work: its weights are prepared once,
when it loads, and its slowest layer goes over the audio fewer times. The
sound is the same and there is nothing to configure.

Time inside the model against `v0.8.0`, on a Ryzen 7 7800X3D and an RTX 4080,
in runs that alternate the two. The gain is the median of the pairs:

| Audio of the sentence | CPU, 4 threads | Gain | GPU | Gain |
|---|---|---|---|---|
| 2.2 s | 515 ms to 452 ms | 1.15 | 53 ms to 53 ms | 1.02 |
| 6.9 s | 2413 ms to 1767 ms | 1.38 | 73 ms to 74 ms | 1.01 |
| 19 s | not measured | | 163 ms to 150 ms | 1.12 |

`v0.8.0` against itself, in the same runs, gave 0.98 to 1.00, so the first two
gains on the GPU are too small to tell from none.

A client sees a smaller part of it. Whole requests on the CPU, for 3.7 s of
audio, were 1.12 times faster (1.04 to 1.24 in five blocks of requests that
alternate the two images).

With the random noise of the model fixed, the audio matches the original at
113 dB or better on the CPU and 64 dB or better on the GPU, and all 72 voices
keep the same duration.

The server does not start when an update of the `kokoro` package changes those
layers, or the ones that the groups below compute. The error names the layer;
`NOTICE-fork.md` says what to do.

## Sentences in groups, on a GPU

When sentences are waiting for the GPU, the model speaks up to 8 of similar
length in one pass. Nobody is held back to form a group: a sentence that finds
the model free is spoken at once, as before. There is nothing to configure, and
a CPU still speaks one at a time, because groups gained nothing there.

Two instances of each version on an RTX 4080, with short and medium sentences in
Portuguese and English at normal speed. Each number is the median of four runs
of 10 seconds that alternate the two versions:

| Situation | `v0.8.0` | Now |
|---|---|---|
| 16 requests at once | 19.5 per second | 29.6 per second |
| 24 requests arriving per second, first audio | 732 ms | 292 ms |
| 16 requests arriving per second, first audio | 168 ms | 138 ms |
| One request alone, first audio | 97 ms | 79 ms |

Other programs were using the machine, so the times of both versions varied a
lot. With the machine calm, the last two rows are the same in both versions,
about 105 ms and 70 ms: groups help when there is a queue, and only then.

The gain is smaller with long texts and mixed speeds, because fewer waiting
sentences have a similar length. With texts of 1 to 6 sentences, speeds from 0.5
to 4 and three formats, 16 requests at once went from 10.5 to 11.4 per second
(median of three runs).

In a group, each sentence has the same duration and the same word times as
alone, in all 72 voices and at speeds 0.5, 1, 2 and 4. The random noise of the
model makes two runs of `v0.8.0` differ by 0.40 dB in Portuguese; `v0.8.0` and
this version differ by 0.42 dB.

A group that does not fit in the memory of the card is spoken one by one, and
every request is answered. The groups were not tested on an AMD card.

In 30 minutes of mixed load, one instance gave 16,300 answers and no error. It
used 2.2 GiB of memory, the same from the middle to the end, and about 1.8 GB of
video memory. The highest memory seen in any run was 2.3 GiB. `Dockerfile.gpu` sets two limits for that, on what PyTorch keeps
for each size of audio. Outside the image, set them too:
`TORCH_CUDNN_V8_API_LRU_CACHE_LIMIT=2000` and
`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`.

## Image flavours

GHCR `ghcr.io/autoeditor-video-or-audio/kokoro-tts-server` publishes two
image flavours per release tag:

| Tag                    | Base image                                          | When to use                                  |
|------------------------|-----------------------------------------------------|----------------------------------------------|
| `:vX.Y.Z-gpu`          | `nvcr.io/nvidia/cuda:12.6.3-cudnn-devel-ubuntu24.04` | NVIDIA host (CUDA 12.x driver installed)     |
| `:latest-gpu`          | rolling pointer to the newest `-gpu` semver         | GPU host, no version pinning                  |
| `:vX.Y.Z-cpu`          | `python:3.12-slim`                                  | CPU-only host (no NVIDIA hardware)            |
| `:latest-cpu`          | rolling pointer to the newest `-cpu` semver         | CPU host, no version pinning                  |

The CPU image is wall-clock slower per synthesis but runs on any x86_64
Linux host. Both flavours ship the same upstream `api/src/` + the same
`server_addons/` routes, so the HTTP contract is identical.

## Run on a GPU host

```bash
mkdir -p ~/works/services/kokoro-tts-server && cd $_
curl -O https://raw.githubusercontent.com/autoeditor-video-or-audio/kokoro-tts-server/master/docker-compose.gpu.prod.yml
curl -O https://raw.githubusercontent.com/autoeditor-video-or-audio/kokoro-tts-server/master/.env.example
cp .env.example .env       # edit MinIO creds + KOKORO_IMAGE_TAG=latest-gpu

# IMPORTANT: chown the host voices dir to container uid 1001 BEFORE the
# first start so the baked-voicepack seed step inside the entrypoint can
# write into the bind mount. Without this the container loops on
# 'Permission denied' / 'File not found: af_heart.pt'.
sudo mkdir -p ./voices && sudo chown -R 1001:1001 ./voices

# Free port 8880 if the upstream container was running here:
docker stop kokoro-fastapi-old 2>/dev/null || true
docker rm   kokoro-fastapi-old 2>/dev/null || true

docker compose --env-file .env -f docker-compose.gpu.prod.yml pull
docker compose --env-file .env -f docker-compose.gpu.prod.yml up -d
curl http://<gpu-host>:8880/health
```

## Run on a CPU host

```bash
mkdir -p ~/works/services/kokoro-tts-server && cd $_
curl -O https://raw.githubusercontent.com/autoeditor-video-or-audio/kokoro-tts-server/master/docker-compose.cpu.prod.yml
curl -O https://raw.githubusercontent.com/autoeditor-video-or-audio/kokoro-tts-server/master/.env.example
cp .env.example .env       # set KOKORO_IMAGE_TAG=latest-cpu

sudo mkdir -p ./voices && sudo chown -R 1001:1001 ./voices

docker compose --env-file .env -f docker-compose.cpu.prod.yml pull
docker compose --env-file .env -f docker-compose.cpu.prod.yml up -d
curl http://<cpu-host>:8880/health
```

## Several instances behind one port

`docker-compose.cluster.yml` is an addition to either prod file. It puts a
small balancer (HAProxy) on the port used today and any number of instances
behind it. Applications keep calling the same address.

```bash
# two instances on a GPU host; on a CPU host use docker-compose.cpu.prod.yml
docker compose --env-file .env -f docker-compose.gpu.prod.yml \
    -f docker-compose.cluster.yml up -d --scale kokoro-tts-server=2
```

Run it again with another number to add or remove instances: the balancer
finds them within seconds and is not restarted. Nothing changes the number by
itself. A container started from the
prod file alone holds the same port, so stop it first.

- A request goes to the instance with the fewest requests under way. When all
  are at `MAX_ACTIVE_SPEECH_REQUESTS`, it waits 2 seconds at the balancer and
  then gets `503` with `Retry-After`.
- An instance that is removed has 60 seconds to finish its answers. When one
  dies, requests that had no audio yet go to another, up to 64 KB of request;
  answers under way are cut.
- Saved voices and download links are shared by all instances.
  `/dev/unload`, `/dev/reload` and `/v1/voices/reload` reach only one of them,
  and no reload is needed after a voice is saved.
- A client that stops reading is disconnected after 60 seconds.

How many instances:

| Host | Instances | Short requests per second |
|---|---|---|
| RTX 4080, 16 requests at once | 1 / 2 / 3 | 12 / 19 / 24 |
| CPU, 8 threads in total, 8 at once | 1 x 8 / 2 x 4 / 4 x 2 | 1.3 / 1.8 / 2.1 |

One request alone takes the same as without the balancer: about 90 ms on the
GPU. On the CPU it takes 0.9 s with 8 threads, 0.9 s with 4 and 1.6 s with 2.
Two instances are a good start for one GPU. These numbers are from `v0.8.0`,
before sentences were spoken in groups: two instances now answer about 30 short
requests per second on the same card.

On a GPU, each instance uses about 2.2 GiB of memory and 1.8 GB of video memory
under load, and three already compete for the same card. On a CPU, choose the
threads per instance with `KOKORO_CPU_THREADS`; instances times threads should
not pass the number of cores. More instances with fewer threads speak more in
total, and each sentence takes longer.

An instance on another machine is one more `server` line in
`balancer/haproxy.cfg`. Its voices folder must have the same files.

## Persisting a weighted voice blend

```bash
# Save a weighted blend that the upstream /v1/audio/voices/combine
# route can't persist (upstream only streams the blob to a tempfile).
curl -X POST http://<host>:8880/v1/voices/save-combined \
  -H 'Content-Type: application/json' \
  -d '{
        "voices": ["pf_dora(0.7)", "pm_alex(0.3)"],
        "name":   "ptbr_warm",
        "overwrite": false
      }'
# -> {"name":"ptbr_warm","path":"/app/api/src/voices/v1_0/ptbr_warm.pt","base_voices":[...]}

curl http://<host>:8880/v1/audio/voices            # 'ptbr_warm' is listed

curl -X POST http://<host>:8880/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"kokoro","input":"Olá","voice":"ptbr_warm","response_format":"mp3"}' \
  --output sample.mp3
```

Validation:
- `name` must match `[A-Za-z0-9_-]{1,64}`.
- `voices[]` requires at least one entry; weights default to 1.0 when
  no `(...)` suffix is present; `weight_sum == 0` returns HTTP 400.
- `overwrite=false` (default) rejects an existing voicepack with HTTP 409.

## Pulling trained voicepacks from MinIO

```bash
# pull every voicepack the tts-trainer fork has uploaded
curl -X POST http://<host>:8880/v1/voices/sync-from-minio
curl http://<host>:8880/v1/audio/voices
```

## Helm / k8s

`helm/` and `k8s/` mirror the omnivoice-tts shape. `helm/values.yaml`
exposes `env.ALLOW_LOCAL_VOICE_SAVING`, `env.MINIO_*`, and a
`persistence.voices` toggle that mounts a PVC at
`/app/api/src/voices/v1_0`. The chart defaults to the `-gpu` image
flavour; override `image.tag` to `latest-cpu` (or a pinned `-cpu`
semver) for a CPU node pool.

## License

Apache 2.0, preserved from upstream. See `NOTICE-fork.md` for the list
of changes layered on top.
