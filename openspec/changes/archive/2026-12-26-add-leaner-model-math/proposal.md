# Make the voice model do less work per sentence

## Why

On a CPU, nearly all the time of a request is spent inside the model. Two
parts of it repeat work:

- 89 layers rebuild their weights on every sentence, although the weights
  never change while serving. The cost does not depend on the length, so it
  only shows on short sentences.
- The normalisation and the activation of the sound generator read and write
  the whole signal several times. This grows with the length of the audio.

Without that work, on 4 threads, the model was about 1.1 times faster on a
sentence of 2 s and 1.3 times on one of 7 s. Tracked in issue #17.

## What Changes

- The weights are prepared once, each time a model is loaded.
- The blocks of the sound generator compute the same result with fewer passes
  over memory.
- The start stops with the name of the layer when the installed `kokoro`
  package no longer has the code that this replaces.

## Impact

- Affected specs: `kokoro-tts-server`, one ADDED requirement.
- Affected code: `server_addons/model.py` (new), `server_addons/engine.py`,
  `server_addons/tests/`, `README-fork.md`. Upstream files are not patched.
- Routes, inputs, settings and the sound do not change.
