## ADDED Requirements

### Requirement: Several Instances Behind One Address
The repository SHALL provide a compose file that runs any number of
instances, on GPU or on CPU, behind the port used by a single one.

#### Scenario: More instances
- **WHEN** the operator raises the number of instances
- **THEN** the new ones MUST receive requests, with no restart of the
  balancer

#### Scenario: Different load
- **WHEN** one instance has more requests under way than another
- **THEN** a new request MUST go to the other one

#### Scenario: Instance removed in order
- **WHEN** an instance is stopped under load
- **THEN** no request MUST fail, provided that its answers end within the
  60 seconds given to it

#### Scenario: Instance lost
- **WHEN** an instance dies under load
- **THEN** requests of up to 64 KB whose answer had not started MUST be
  answered by another one

#### Scenario: All instances full
- **WHEN** every instance is at its limit
- **THEN** the balancer MUST answer `503` with `Retry-After` after a short
  wait

### Requirement: Instances Share Voices And Downloads
Instances that share the voices folder and the temporary folder SHALL give
the same answers.

#### Scenario: Voice saved through one instance
- **WHEN** a voice is saved, or replaced under the same name
- **THEN** every instance MUST speak the new one on its next use

#### Scenario: Voice being saved
- **WHEN** a voice is being written
- **THEN** no instance MUST see it half written

#### Scenario: Download link
- **WHEN** a client follows a download link
- **THEN** any instance MUST be able to answer it

### Requirement: Registry Keeps Three Versions
The pipeline SHALL keep the current version and the two before it, GPU and
CPU, and delete older ones.

#### Scenario: New release
- **WHEN** a release is published
- **THEN** every package entry of the three newest versions MUST stay, however
  many entries an image takes
- **AND** every entry of older versions MUST be deleted
