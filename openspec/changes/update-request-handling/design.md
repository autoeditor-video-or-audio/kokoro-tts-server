# Design

## Context

`api/` is never patched, so that an upstream update stays a plain merge. The
fork already imports the upstream application and adds to it.

## Decisions

- **Replace functions at startup, in one module.** `server_addons/engine.py`
  replaces the few upstream functions involved. It stops the start with a
  clear error when one of them no longer exists, so an upstream update cannot
  drop the fix in silence. Copying upstream files was rejected, because each
  update would become a manual merge.
- **A thread per queue instead of locks.** An executor with one worker is a
  queue in order of arrival. Work that has not started can be cancelled, and
  waiting work holds no thread of the shared pool. Each request has at most
  one sentence in the queue, so a long text cannot shut the others out.
- **Reuse the upstream bodies.** `convert_audio` and `phonemize_text` are
  `async` functions that never wait. They run as they are, in a thread.
- **End a request with an error, not with a cancellation.** When a client
  leaves, its next sentence fails with `ClientLeft`. Upstream closes encoders,
  files and temporary voices when an error happens, and skips part of that when
  the task is cancelled. An encoder that is never closed, or is closed while in
  use, crashes the process. So the middleware does not pass the disconnection
  on to Starlette, which would cancel. A first version cancelled the request,
  and the review showed that it could bring the server down.
- **Hold the status line until there is audio.** Upstream sends `200` before it
  generates anything. Held, a failure is a real `500`, and a balancer can still
  give the request to another instance.
- **Limit in a middleware.** It answers before any work starts. It sits inside
  the CORS middleware, so that a browser can read the `503`. The body is read
  and the key checked before a request counts, and the time spent sending does
  not count, so neither a stranger nor a slow reader can fill the server.

## Alternatives not taken

- Joining sentences of several requests in one model run: the decoder
  normalizes over the whole length, so the audio would change.
- Faster model runs: removing the weight normalization, plain LSTM calls and
  the inference mode kept the audio identical and brought no gain that could
  be told from noise.

## Risks

- The replaced functions follow upstream `v0.11.0`. A test covers each one.
