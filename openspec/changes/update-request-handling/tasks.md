# Tasks

## 1. Model queue and encoding

- [x] 1.1 Tests, failing first: slow readers, order of arrival, abandoned
      sentences, encoding off the event loop, leaving during an encoding
- [x] 1.2 `server_addons/engine.py` with the replacements, and the check
      that upstream still has them

## 2. Phoneme routes

- [x] 2.1 Tests, failing first: one pipeline per language, event loop free,
      same errors, key check
- [x] 2.2 Fork route for `/dev/phonemize`, and `generate_from_phonemes`
      through the model queue

## 3. Limit

- [x] 3.1 Tests, failing first: `503` with `Retry-After`, place given back,
      client that leaves, `0` turns it off
- [x] 3.2 Middleware and `MAX_ACTIVE_SPEECH_REQUESTS` in both compose files

## 4. Docs

- [x] 4.1 `.env.example`, `README-fork.md` and `NOTICE-fork.md`

## 5. Validation

- [x] 5.1 Fork and upstream suites pass. With the replacements installed, only
      the 3 upstream tests that check the replaced code itself fail
- [x] 5.2 Both images build and answer
- [x] 5.3 Same audio lengths and phonemes as `v0.7.0`
- [x] 5.4 Load, slow readers, abandoned requests, overload and memory
      measured on the image
- [x] 5.5 `openspec validate update-request-handling --strict`
