# Tasks

## 1. Model

- [ ] 1.1 Tests, failing first: same output as the original block, weights
      prepared after each load, start stopped by a changed layer
- [ ] 1.2 `server_addons/model.py`, installed by `engine.py`

## 2. Docs

- [ ] 2.1 `README-fork.md`: what changed and the measured numbers

## 3. Validation

- [ ] 3.1 Fork and upstream suites
- [ ] 3.2 Both images build and speak, also after `/dev/unload` and
      `/dev/reload`, with the time per sentence before and after
- [ ] 3.3 Sound with fixed noise, and the duration of all 72 voices
- [ ] 3.4 Time per sentence against `v0.8.0` on CPU and GPU, in alternating
      pairs, with a control that compares `v0.8.0` with itself
- [ ] 3.5 `openspec validate add-leaner-model-math --strict`
