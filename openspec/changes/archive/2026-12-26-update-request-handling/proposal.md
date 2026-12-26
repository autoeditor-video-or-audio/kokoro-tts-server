# Keep the server answering under heavy use

## Why

A few requests can stop the server for everyone:

- Four clients that stop reading a long audio block every other speech
  request, because only four chunks are processed at once and each one
  keeps its place while its audio is being sent.
- Encoding, and both phoneme routes, run on the event loop. Nothing else
  is answered meanwhile, `/health` included.
- `/dev/phonemize` loads a language again on every call and never releases
  it: 8 MB per English call.
- The queue has no limit, so clients give up, try again and make it longer.

Tracked in issues #7 and #8, parts of #6.

## What Changes

- One queue for the model, in order of arrival, on a thread of its own. It
  replaces the limit of four chunks and the threads waiting on a lock.
- Encoding runs outside the event loop.
- A request whose client left is stopped, also with `stream: false`.
- A limit for the speech requests accepted at once,
  `MAX_ACTIVE_SPEECH_REQUESTS`. Above it the answer is `503` with
  `Retry-After`. `0` turns it off.
- `/dev/phonemize` keeps one pipeline per language and runs on a thread of
  its own. `/dev/generate_from_phonemes` uses the same queue as speech.

## Impact

- Affected specs: `kokoro-tts-server`, five ADDED requirements.
- Affected code: `server_addons/`, both prod compose files,
  `.env.example`, `README-fork.md` and `NOTICE-fork.md`. Upstream files are
  not patched: the functions are replaced when the fork starts.
- Paths, inputs, outputs and audio do not change. New answers: `503` above
  the limit, and `500` where a failure before the first audio used to be a
  `200` cut short.
- The websocket routes use the same queue and are not counted in the limit.
