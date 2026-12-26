# Tasks

## 1. Upstream merge

- [x] 1.1 Merge upstream tag `v0.11.0` with a merge commit
- [x] 1.2 Keep the fork's `ci.yml` and keep `test_client_image.yml` deleted
- [x] 1.3 Confirm `api/src/` has no difference from the tag

## 2. Fork layer

- [x] 2.1 Tests for the 401 behaviour of the fork routes, failing first
- [x] 2.2 Apply `require_api_key` to the fork router
- [x] 2.3 Port the jemalloc change to `Dockerfile.cpu`; update both headers
- [x] 2.4 Pass the new settings through both prod compose files
- [x] 2.5 Run the MinIO sync route off the event loop, one at a time, with
      a test that fails first

## 3. Docs

- [x] 3.1 `NOTICE-fork.md` and `README-fork.md` name `v0.11.0`
- [x] 3.2 `.env.example` and `docs/generation-parameters.md` describe the
      new settings and the `download_format` 422 rule

## 4. Validation

- [x] 4.1 Upstream and `server_addons` tests pass
- [x] 4.2 Both images build, answer `/health` and list the baked voices
- [x] 4.3 Fork routes and the startup sync keep their contract on the image
- [x] 4.4 A key set only in `.env` is enforced through the fork compose
- [x] 4.5 Improvements checked on the image and compared with `v0.9.0`
- [x] 4.6 `openspec validate update-upstream-kokoro-fastapi-v0-11-0 --strict`
