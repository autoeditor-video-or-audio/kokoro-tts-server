# Share the requests between several server instances

## Why

One container holds the port. A second one needs another port, and every
application would have to know both. When the only one restarts, nothing is
spoken for about 20 seconds. One instance also uses about a third of the
GPU, so there is room for more. Tracked in issue #9, part of #6.

## What Changes

- `docker-compose.cluster.yml`, an addition to either prod compose file: any
  number of instances behind the port used today, chosen with `--scale`.
- HAProxy as the balancer, with its configuration in `balancer/haproxy.cfg`.
  It finds instances through Docker's name service, gives each request to the
  one with the least work, and tries another when one is gone.
- A voice replaced on disk is loaded again when it is next used, and
  `save-combined` writes a voice at once. Instances share the folder, so each
  one must notice what another saved.
- Both images own the folder of the download links, so that a volume shared
  by the instances can be mounted there.
- The registry keeps three versions (issue #10).

## Impact

- Affected specs: `kokoro-tts-server`, three ADDED requirements.
- Affected code: the two new files, `server_addons/engine.py`,
  `server_addons/router.py`, both Dockerfiles, `.env.example`,
  `README-fork.md`, `NOTICE-fork.md` and `.github/workflows/ci.yml`.
- The single instance compose files keep working as they are.
- Instances on one GPU share it. The gain measured with two is about 60%.
