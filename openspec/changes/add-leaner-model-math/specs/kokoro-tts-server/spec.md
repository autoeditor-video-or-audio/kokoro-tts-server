## ADDED Requirements

### Requirement: Model Work Is Not Repeated
The server SHALL prepare the weights of the model once per load, and SHALL
compute the sound generator without changing what is heard.

#### Scenario: Same audio
- **WHEN** the same phonemes, voice, speed and random noise go through the
  model of the fork and the original one
- **THEN** both MUST give the same number of samples
- **AND** the difference MUST be at least 60 dB below the audio

#### Scenario: Model loaded again
- **WHEN** the model is unloaded and loaded again
- **THEN** its weights MUST be prepared before the next sentence

#### Scenario: Layer changed by an update
- **WHEN** the installed `kokoro` package has different code in a layer that
  the fork replaces
- **THEN** the server MUST NOT start, and the error MUST name that layer
