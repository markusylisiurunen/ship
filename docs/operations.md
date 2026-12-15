# Ship operations reference

## Upgrade an existing Ship server

Pause deployments and update Ship on operator machines and in CI together. Keep an SSH session open and make sure you can reach the provider console. If your agent offers multiple keys, configure `IdentityFile` and `IdentitiesOnly yes` first. The server will allow three authentication attempts per connection.

Run `ship setup box` during a maintenance window. Ship preserves the routes in its existing Caddyfile and leaves app releases, secrets and volumes in place. It enables Docker live restore before restarting Docker and restarts Caddy to move its admin API to a private socket. Expect a brief interruption. If setup is interrupted, run it again. Unchanged Docker and Caddy configurations don't trigger another restart.

Run `ship status box` before resuming deployments. Use `ship maintain box` for package upgrades on an existing server. Add `--reboot` if a reboot is needed and the downtime is acceptable. Use the updated CLI for subsequent operations. The old CLI expects Caddy on TCP port 2019.

The new build limits apply on the next build. Setup doesn't recreate containers or networks. The process limit applies when Ship next creates each container, including during rollback. Check thread-heavy apps before deploying. Docker's default logging and port settings apply to new containers and new bridge networks respectively. Ship already publishes app ports explicitly on loopback.

## Server defaults

- **Ubuntu:** Setup enables clock synchronization and UTC, disables automatic core dump storage and keeps a persistent journal for up to 30 days with a 500 MiB budget and a 2 GiB free-space target. SSH gives clients 30 seconds to authenticate and throttles unauthenticated connections starting at 10, refusing new ones at 60.
- **Swap:** Setup leaves existing swap alone. Otherwise it creates a 2 GiB swap file, sets swappiness to 10 and requires another 5 GB free on the Ship filesystem. Configure swap yourself first if the filesystem doesn't support swap files.
- **Builds:** Dockerfile `RUN` steps share a systemd slice with CPU weight 20 (default 100), 60% of host RAM and up to 512 MiB of swap. This requires Docker with systemd and cgroup v2. Heavy builds can fail at the limit. Image transfers, the Docker daemon and running apps are outside that budget. Docker targets 10 GB of build cache during garbage collection. This is not a disk quota.
- **Docker:** Ship sets a 60-second daemon shutdown timeout and enables live restore for compatible daemon restarts. Container stop deadlines still apply. The default local log driver rotates three 10 MiB files per container. Published ports default to loopback on the default bridge and new user-defined bridges. Explicit host addresses override that default.
- **Caddy:** The admin endpoint is `unix//run/ship-caddy/admin.sock`. Clients have 10 seconds to send headers and two minutes between requests. Systemd waits five seconds after a failure and allows five starts per minute.

## Access and ownership

Ship assumes one trusted operator with administrative access to every app. For CI, provision an SSH key and verified `known_hosts` entry before invoking Ship. Setup preserves the SSH port and enables UFW for SSH and web traffic.

Use a lowercase DNS label of 2–63 characters for `app`. Reserve those Docker container names and the `ship/` image namespace for Ship. Deleting a local `ship.toml` doesn't remove the app or its data. The build context comes from `git archive`. Use `ARG VERSION` in the Dockerfile to read the commit SHA.

Ship stores secrets in root-only files on the server. Administrators and anyone with Docker access can read them. Keep secrets out of build contexts, command arguments and logs.

Set `docker_socket = true` at the top level of `ship.toml` to mount `/var/run/docker.sock` at the same path inside the container. **This grants effective root access to the host.** Use it only for trusted images and code. The socket is absent by default.

## Runtime configuration and CI secrets

Put top-level settings such as `secrets` before `[env]` and `[labels]`. Quote label names containing dots. Ship reserves `ship.*` for its own metadata. Runtime environment values must be single-line strings. Ship does not expand `$VARIABLES` or allow the same key in `[env]` and `secrets`.

For an app declaring `secrets = ["SIGNING_KEY"]`, use this GitHub Actions step after installing Ship and configuring SSH:

```yaml
- name: Deploy API
  working-directory: apps/notes-api
  env:
    SIGNING_KEY: ${{ secrets.SIGNING_KEY }}
  run: ship deploy --secrets-from-env
```

Only declared keys are supplied. Each secret must be one nonempty UTF-8 line of at most 64 KiB. Ship passes secrets to the running container, never to the image build. A failed candidate leaves saved secrets unchanged. Rollback restores the earlier release’s configuration, including its `[env]` values and labels, but uses the latest saved secrets.

## Routing and readiness

The most specific route prefix wins. Caddy strips the prefix before forwarding. With `path = "/api"`, `check = { http = "/ready" }` probes `/ready` directly on the container. `verify = "/ready"` probes `/api/ready` through Caddy at the origin, bypassing upstream DNS and proxies. HTTPS verification allows up to 90 seconds. Both HTTP probes require 2xx without authentication or redirects.

Keep readiness checks fast and safe to repeat. `ship status` runs them too. Each attempt has three seconds. A timeout can leave a command running inside the container.

## Private connections

`network = "notes"` creates or joins the Docker network `ship-notes`. Use application authentication. Private callers should reconnect and resolve the app name again when a release changes.

- Attach a separately managed service to `ship-notes` to reach it without publishing a host port. Docker-published ports can bypass UFW. Ship publishes its own app ports only on loopback.
- To reach a service on the host, use `host.docker.internal`. The service must listen on a reachable address and the firewall must allow the intended network.

## Storage and replacement

Ship mounts a named Docker volume (`ship-notes-db` for `notes-db`) at `data`. Make the directory writable by the container's runtime user. Ship doesn't manage migrations.

If either release requires exclusive access, the transition is exclusive. Set `rollback = "auto"` on an exclusive release **only if the old code can safely run after the new version has written data**. On startup failure, Ship then attempts to restart the last good release. The default is `"manual"`.

Each container keeps its own `stop` setting, including during rollback. Docker sends the image's stop signal and waits `"10s"` by default before killing the process. Use a whole number of seconds such as `"30s"` or `"infinite"` to wait indefinitely. An unresponsive process can then block server changes indefinitely. Host shutdown and daemon restarts have separate limits.

## Job timing and recovery

Use whole-minute intervals and unique lowercase DNS labels for job names. Ship runs the argument list directly without a shell. Jobs share the container's files, environment and resource limits. Deploy and rollback activate the selected release's job definitions.

A systemd timer checks once a minute. Scheduled intervals count from the triggering minute. Manual runs reset the interval from their actual start. Missed intervals produce one run. Different jobs may run together. During deployment or maintenance, due jobs wait for the next tick.

If a worker disconnects, the command may still be running. Ship checks the Docker execution ID and blocks retries and server changes while the outcome is unknown. Inspect the reported container with `docker top` and check the backup destination. If Docker has forgotten the execution ID, confirm the job finished before planning a safe container restart.

## Inspect the host

Ship serializes server changes. If a deployment worker itself was interrupted, the next change recovers unfinished work. Inspect the host with `docker ps`, `docker logs notes` and `journalctl -u caddy`. Treat logs and release records under `/var/lib/ship/apps/<app>/` as sensitive.

Maintenance keeps current and previous images and never prunes volumes. Allow disk space for Docker's build cache and memory for builds and overlapping releases. Rebuild apps to update their base images.
