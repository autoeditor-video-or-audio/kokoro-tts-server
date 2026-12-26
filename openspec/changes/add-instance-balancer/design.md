# Design

## Decisions

- **An existing balancer, not code of ours.** HAProxy has the queue, health
  checks, retries and discovery needed here, in one small file.
- **An addition to the prod files, not copies.** The cluster file only removes
  the container name and the host port and adds the balancer, so GPU and CPU
  use the same one and the settings stay in one place.
- **Fewest requests under way, not turns.** Texts differ in length and machines
  in speed. The instance that finishes sooner gets more.
- **Same limit on both sides.** The balancer sends each instance at most
  `MAX_ACTIVE_SPEECH_REQUESTS`. When all are full, a request waits 2 seconds at
  the balancer and then gets `503` with `Retry-After`.
- **Try again on another instance** when the connection fails, closes with no
  answer, or answers `503`. This is safe because the instance starts its answer
  only with the first audio, and speaking a text twice does no harm. An answer
  already started cannot be moved. The balancer can repeat only a request it
  holds whole, so it waits for all of it and has room for 64 KB.
- **The registry cleanup counts versions.** An image takes one to three package
  entries, so keeping a number of entries cut a backup in half.
- **Shared folders instead of a shared service** for voices and download links.
  The voice cache checks the time of the file, which also covers a voice
  replaced under the same name on a single instance.

## Limits

- `POST /dev/unload`, `/dev/reload` and `/v1/voices/reload` reach one instance.
- All instances of a compose project are on one machine. Instances on other
  machines are listed by hand in `balancer/haproxy.cfg`, and need the voices
  copied or a shared folder.
- The balancer itself is one container. Docker restarts it.
