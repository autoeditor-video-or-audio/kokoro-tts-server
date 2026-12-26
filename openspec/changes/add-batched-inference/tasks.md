# Tasks

## 1. Several sentences in one pass

- [x] 1.1 Tests, failing first: a group against the same sentences one by one,
      with fixed noise, for mixed lengths and speeds; the start check for each
      part used
- [x] 1.2 `server_addons/batch.py`

## 2. Queue

- [x] 2.1 Tests, failing first, with a fake model: how groups are formed, oldest
      first, client that left, cancelled websocket, error in a group, memory
      shortage, error of one sentence, word times with numbers in Portuguese
      while other phonemes are made, unload and reload
- [x] 2.2 The queue tests that exist today run on both paths, CPU and GPU
- [x] 2.3 `server_addons/engine.py`, on a GPU only
- [x] 2.4 The limit on the padded size, measured in expected length, at speeds
      0.5 and 1

## 3. Docs

- [x] 3.1 `README-fork.md`: measured numbers and memory per instance;
      `NOTICE-fork.md`: what to compare after an update

## 4. Validation

- [x] 4.1 Fork and upstream suites
- [x] 4.2 Both images build and speak: formats, speeds, blend, captions,
      websocket, unload and reload
- [x] 4.3 Load over HTTP against `v0.8.0`, two instances each, three runs
      alternating
- [x] 4.4 Sound: the 72 voices, speeds 0.5, 2 and 4, Portuguese and English
- [ ] 4.5 A person listens to Portuguese samples of both versions
- [x] 4.6 A test container limited to a part of the card, so that a group does
      not fit in it, and 30 minutes of load
- [x] 4.7 `openspec validate add-batched-inference --strict`
