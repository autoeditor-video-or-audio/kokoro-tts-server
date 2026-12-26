## ADDED Requirements

### Requirement: No Client Stops The Others
The server SHALL run the model for one sentence at a time, in order of
arrival, and SHALL NOT let a client that reads slowly keep the others
waiting.

#### Scenario: Clients that stop reading
- **WHEN** more clients than the old limit of four ask for a long audio and
  stop reading it
- **THEN** an ordinary speech request from another client MUST still be
  answered

#### Scenario: Long text and short text together
- **WHEN** a short request arrives while a long text is being spoken
- **THEN** the short one MUST wait at most for the sentences already in the
  queue, not for the end of the long text

#### Scenario: Client that leaves the queue
- **WHEN** a client leaves before its next sentence starts
- **THEN** that sentence MUST NOT be generated, with `stream` true or false

### Requirement: Event Loop Stays Free
Audio encoding, `POST /dev/phonemize` and `POST /dev/generate_from_phonemes`
SHALL NOT keep the server from answering other requests.

#### Scenario: Health check during the work
- **WHEN** one of them is working and a client calls `GET /health`
- **THEN** the server MUST answer without waiting for it to finish

#### Scenario: Client that leaves during an encoding
- **WHEN** the client leaves while its audio is being encoded
- **THEN** the encoder MUST be closed, and only after that encoding ends,
  in every format, with `stream` true or false, with or without a download
  link

### Requirement: Answer Starts With The First Audio
The speech routes SHALL send the status line only when there is audio to
send, or when the request fails.

#### Scenario: Failure before any audio
- **WHEN** the generation fails before the first audio
- **THEN** the server MUST answer `500`, not a `200` that is cut short

### Requirement: Phoneme Routes Do Not Accumulate Memory
`POST /dev/phonemize` SHALL load each language at most once and SHALL keep
the inputs, outputs, errors and key check of the upstream route.

#### Scenario: Repeated calls
- **WHEN** many calls use the same language, the first ones at the same time
- **THEN** the server MUST create one pipeline for that language
- **AND** the phonemes MUST be the same as with one call at a time

#### Scenario: Key required
- **WHEN** `API_KEYS` is set and the call has no valid key
- **THEN** the server MUST answer `401`

### Requirement: Limit Of Speech Requests
The server SHALL accept at most `MAX_ACTIVE_SPEECH_REQUESTS` speech requests
at once over HTTP. A request counts while it waits for the server or uses
it, not while it is being uploaded or its audio is being sent. A request
without a valid key does not count.

#### Scenario: Server full
- **WHEN** a speech request arrives and the limit is reached
- **THEN** the server MUST answer `503` with a `Retry-After` header, before
  any work starts
- **AND** `GET /health` and the voice list MUST still be answered

#### Scenario: Place given back
- **WHEN** an accepted request ends, fails or loses its client
- **THEN** the server MUST accept a new one in its place

#### Scenario: Clients that stop reading
- **WHEN** as many clients as the limit stop reading their audio
- **THEN** the server MUST still accept a new request

#### Scenario: Limit turned off
- **WHEN** `MAX_ACTIVE_SPEECH_REQUESTS` is `0`
- **THEN** the server MUST accept every request
