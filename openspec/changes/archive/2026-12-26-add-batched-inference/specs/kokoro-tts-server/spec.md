## MODIFIED Requirements

### Requirement: No Client Stops The Others
On a CPU the server SHALL speak the waiting sentences one at a time, in order of
arrival. On a GPU it SHALL speak them in groups: the sentence that waits the
longest is always in the next group, and the others may go before sentences that
arrived earlier. The server SHALL NOT let a client that reads slowly keep the
others waiting.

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
- **THEN** that sentence MUST NOT be generated, with `stream` true or false,
  also when others that waited with it are

## ADDED Requirements

### Requirement: Waiting Sentences Are Spoken Together
On a GPU the server SHALL speak sentences that are already waiting together, up
to 8 of similar length, without changing what is heard and without holding a
sentence back to form a group.

#### Scenario: Sentence that is alone
- **WHEN** a sentence arrives and the model is free
- **THEN** the server MUST speak it at once

#### Scenario: Same audio in a group
- **WHEN** sentences of different lengths, voices and speeds are spoken in one
  group
- **THEN** each one MUST have the same number of samples as when spoken alone
- **AND** word times MUST be the same

#### Scenario: Group that does not fit in the memory of the card
- **WHEN** a group fails for lack of memory
- **THEN** its sentences MUST be spoken one at a time, and every request
  answered

#### Scenario: Sentence that causes an error
- **WHEN** one sentence of a group causes an error
- **THEN** only its request MUST fail, and the server MUST answer the next ones
- **AND** audio of that request made before the error MUST still be delivered
