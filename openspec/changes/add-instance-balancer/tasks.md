# Tasks

## 1. Shared state

- [x] 1.1 Tests, failing first: voice replaced on disk, voice never half
      written, nothing left by a failed save
- [x] 1.2 Voice cache that checks the file, and `save-combined` that writes at once
- [x] 1.3 Folder of the download links in both images

## 2. Balancer

- [x] 2.1 `balancer/haproxy.cfg` and `docker-compose.cluster.yml`, checked by
      their own tools

## 3. Registry

- [x] 3.1 Cleanup that counts versions, not package entries, tried on the real
      list of the registry without deleting

## 4. Docs

- [x] 4.1 `README-fork.md`, `NOTICE-fork.md` and `.env.example`

## 5. Validation

- [x] 5.1 Capacity with 1, 2 and 3 instances on GPU, and with 1, 2 and 4 on CPU
- [x] 5.2 Scaling, stopping and killing an instance under load
- [x] 5.3 Shared voices, download links, long answers, streaming, websocket
- [x] 5.4 The single instance files still work
- [x] 5.5 `openspec validate add-instance-balancer --strict`
