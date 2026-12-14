# Ship

Deploy apps from Git to one Ubuntu VPS. Each app has a Dockerfile and a `ship.toml`. Ship builds on the server and checks the new release. Give it a domain and Caddy serves it over HTTPS.

```console
$ ship deploy
notes → box  7c1ad42f
Building on the server…
Built in 3.2s
Checking readiness…
Verifying HTTPS…
Live at https://notes.example.com
```

## Prepare a server

Install the CLI on macOS or Linux with `go install .` from this checkout (Go 1.25.1 or later). Put `$(go env GOPATH)/bin` on your `PATH` if needed. The CLI uses your `git` and `ssh`. You don't need local Docker or a provider API token.

1. Create a **fresh Ubuntu 24.04 or 26.04 LTS** server with your SSH public key. Allow SSH, HTTP and HTTPS in any provider firewall. Use root or an administrator with passwordless sudo. Ship assumes one trusted operator with administrative access to every app.
2. Set up an SSH alias such as `box` or use `user@host` directly. Connect with `ssh box` and verify the host key fingerprint through the provider console. Ship requires a known host key and key-based login. In CI, provision a verified `known_hosts` entry and key before invoking Ship.
3. Run `ship setup box`. You can repeat this command. It keeps the SSH port, disables password login, enables UFW for SSH and web traffic, and configures daily Ubuntu security updates. It installs Docker Engine, Buildx and Caddy. Ship owns the Caddyfile. Setup refuses to adopt existing Docker or Caddy installations.
4. Point your domain at the VPS. Make sure every A and AAAA record reaches it. Caddy needs public reachability to get a certificate.

## Deploy an app

Commit this `ship.toml` beside your Dockerfile:

```toml
app = "notes"
server = "box"
domain = "notes.example.com"
```

For a first deployment, this Dockerfile serves a single page:

```dockerfile
FROM busybox:1.37
RUN mkdir /www && echo 'Hello from Ship' > /www/index.html
CMD ["httpd", "-f", "-p", "8080", "-h", "/www"]
```

Run `ship deploy` after committing both files. Ship sends that directory from the current Git commit, including in a monorepo. It rejects uncommitted changes there. A push is optional. Only tracked files in the Git archive are available to the build. Don't commit secrets. The Dockerfile can use `ARG VERSION` for the commit SHA.

By default Ship waits up to 30 seconds for `GET /` on port 8080 to return 2xx. Listen on `0.0.0.0`. Change the port with `port = 3000`. To check readiness, set `check = { http = "/ready" }` or run a command inside the container with `check = { command = ["/app/ready"] }`. Exit zero when ready. Checks run repeatedly, including during `ship status`. Keep them safe to repeat and fast: Ship waits three seconds per attempt. A timed-out Docker client doesn't necessarily stop the command inside the container.

For public apps, Ship separately checks HTTPS at the origin after routing traffic, bypassing upstream DNS and proxies. Set `verify = "/live"` to check a different path than `/`. Both paths are relative to the app's route prefix. Use a URL that returns 2xx without authentication or redirects. A command check works with a public domain too.

The app name identifies the deployment on this server. Use a unique lowercase DNS label of 2–63 characters. Deploying the same name replaces that app. Reserve those Docker container names and the `ship/` image namespace for Ship. Deleting the local file doesn't delete an app or its data.

## Share a domain or private network

A frontend can own `example.com` and a second app can serve its API:

```toml
app = "notes-api"
server = "box"
domain = "example.com"
path = "/api"
network = "notes"
check = { http = "/ready" }
verify = "/ready"
secrets = ["SIGNING_KEY"]
```

- **Browser:** `/api/notes` goes to the API as `/notes`. Other paths go to the frontend. The most specific path prefix wins. Each app deploys independently.
- **Server:** apps with `network = "notes"` share the Docker network `ship-notes`. They call `http://notes-api:8080/notes` directly using the app's listening port. Omit `domain` for a private service. Omit both `domain` and `network` for an isolated worker. Use application authentication and group only apps that trust each other. Private callers should reconnect and resolve the name again when a release changes.
- **Other services:** you can also attach a separately managed database to `ship-notes` without publishing a host port. Ship creates the network if absent. For a service on the host, `host.docker.internal` maps to the Docker host gateway. The service must listen on a reachable address and the firewall must allow the intended network. Docker-published ports can bypass UFW. Ship publishes its own app ports only on loopback.

## Secrets

Run `ship secret set SIGNING_KEY` from the app directory. Enter a single line at the hidden prompt or pipe it on stdin. Ship checks for missing keys before building. It passes only declared secrets to the app as environment variables on the next deploy or rollback. The server stores them in root-only files. Administrators and anyone with Docker access can read them. Keep originals elsewhere.

## Deploy a private service

For example, build a database image from `postgres:18` and connect from another app on the same network at `notes-db:5432`:

```toml
app = "notes-db"
server = "box"
network = "notes"
secrets = ["POSTGRES_PASSWORD"]
check = { command = ["pg_isready", "-h", "127.0.0.1"] }
data = "/var/lib/postgresql"
deploy = "exclusive"
stop = "1m"
memory = "1g"
cpus = 2
```

A private service with a command check needs no HTTP listener or host port. `memory` and `cpus` limit the running container, including jobs. Both are optional. `data` mounts the app's named Docker volume (`ship-notes-db` here). Make the directory writable by your runtime user. Back up data off the server and test restores.

## Replace a release

Ship builds before stopping anything. Choose a strategy explicitly if you set `data`:

- `deploy = "overlap"` (default without `data`): start the candidate alongside the current release. Switch traffic after readiness and retire the old container after verification. Both versions must be safe to run together, including against shared files and external databases.
- `deploy = "exclusive"`: stop the old container before starting the candidate. Expect a short outage. Use this for a single writer, even if its data lives elsewhere. If either release requires exclusive access, the transition is exclusive.

After an exclusive start fails, Ship leaves the app stopped. Check data compatibility before `ship rollback` starts the last good image. Set `rollback = "auto"` on an exclusive release **only if the old code can safely run after the candidate has started**. Ship then removes the failed candidate and restarts the old container. The default is `"manual"`. Neither mode reverses data changes. Ship doesn't manage migrations.

`stop` controls how long Docker waits after sending the image's stop signal before killing the process. The default is `"10s"`. Set `stop = "infinite"` to let a process finish without a forced deadline. The stopping container's own setting applies, including during rollback. An unresponsive process can block changes on the server indefinitely. Host shutdown and daemon restarts have their own limits.

## Schedule commands

Add this to the database example after all top-level settings. Include the backup program and its dependencies in the image and declare the credentials it needs in `secrets`.

```toml
[[jobs]]
name = "backup"
every = "30m"
command = ["/app/backup", "--upload"]
```

Ship uses the local Docker Engine socket to run the argument list directly in the active container. The command can access the app's files and environment. Have it create a consistent snapshot, upload it to your storage provider and exit nonzero on failure. Never put secrets in command arguments or output.

A systemd timer checks once a minute. Jobs are due on the first tick. Scheduled runs count intervals from the triggering minute, so worker startup time does not shift the schedule. Manual runs reset the interval from their actual start. Missed intervals coalesce into one run. A job never starts twice concurrently. Different jobs may run together. During a deployment or maintenance, due jobs wait for the next tick. While jobs run, server changes fail fast so you can retry after they finish. Deploy and rollback use the jobs declared by the active release.

If a worker disconnects, Ship checks the saved Docker exec ID before retrying the job or changing the server. If Docker cannot confirm the command exited, Ship blocks those operations until it can confirm an exit or the original container process has stopped. Inspect the reported container with `docker top` and check the backup destination. If Docker has forgotten the exec, plan a safe container restart after confirming the job has finished.

```sh
ship run backup          # run now and wait for the result
ship logs --job backup   # last 100 lines from the latest run (up to 64 KiB)
ship status              # includes last start, outcome and last success per job
```

## Operate and recover

```sh
ship status box           # all apps, free space and reboot requirement
ship logs box:notes -f    # follow from anywhere with SSH access
ship status               # current app from its directory
ship logs --failed        # last failed build or startup
ship rollback             # reuse the previous image and current secrets
ship maintain box         # package upgrades, old Ship image cleanup and app checks
ship maintain box --reboot
```

Ship serializes changes on the server. Once a deploy starts its systemd job it survives an SSH disconnect. Check `ship status box` before retrying. If the job itself was interrupted, the next change recovers unfinished work.

Maintenance can restart services. Only `--reboot` permits a requested reboot, then Ship reconnects and checks the apps. Maintenance keeps current and previous images and never prunes volumes. Monitor disk space, including Docker build cache, and leave enough memory for builds and overlapping releases. Rebuild apps to update their base images.

There is no resident Ship process or laptop inventory. On the host, use `docker ps`, `docker logs notes` and `journalctl -u caddy`. Release records live under `/var/lib/ship/apps/<app>/`. Treat that directory and app logs as sensitive.

## Development

Use Go 1.25.1+, Bash and Python 3.12+ with its standard library. Run `go run . --help` from a fresh checkout. `./check` runs formatting checks, vet, Go tests, shell syntax checks and Python tests without credentials or a VPS. Run a focused test with `go test -run TestConfig` or `PYTHONPATH=server python3 -B -m unittest discover -s tests -k Routing`.

`go build -o ship .` embeds the server scripts. Rebuild after changing them. CI checks pull requests and main.

## Release the CLI

Tag releases `vYYYY.M.N` using the UTC year and month without leading zeros. Start at `0` each month and increment the last number for each release: `v2026.12.0`, `v2026.12.1`, then `v2027.1.0` in January.

Pushing the tag triggers CI to check the code and publish macOS and Linux binaries for arm64 and amd64 with SHA-256 checksums.
