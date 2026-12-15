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

## Set up a server

On macOS or Linux, install Ship with `go install .` from this checkout (Go 1.25.1+). Make sure `$(go env GOPATH)/bin`, Git and SSH are on your `PATH`. Docker runs on the server.

1. Create a **fresh Ubuntu 24.04 or 26.04 LTS** VPS with your SSH public key. Allow SSH and TCP ports 80 and 443 through the provider firewall. Point your domain’s A and any AAAA records at the server.
2. Connect as root or a user with passwordless sudo. We’ll use the SSH alias `box` throughout. You can also use `user@host`. Setup allows three SSH authentication attempts per connection. If your agent offers several keys, set `IdentityFile` to the correct key and `IdentitiesOnly yes` for `box` in `~/.ssh/config` first. Run `ssh box` and verify the host key against the provider console.
3. Run `ship setup box`. Ship upgrades Ubuntu packages on first setup, disables password login, configures the firewall and security updates, and installs Docker and Caddy. Setup reports pending reboots but never reboots the server. Ship manages the Caddyfile and won’t adopt an unrelated Docker or Caddy installation.

If a previous version of Ship set up the server, [rerun setup during a maintenance window](docs/operations.md#upgrade-an-existing-ship-server) before deploying, rolling back, setting secrets or running maintenance.

## Deploy your first app

In your app’s Git repository, put `ship.toml` beside your Dockerfile. Substitute your domain:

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

Commit both files and run `ship deploy` from that directory. Ship requires a clean app directory and sends only its contents from the current commit, even in a monorepo. No push required.

Listen on `0.0.0.0:8080` or set `port` to match your app. Ship gives the container 30 seconds to become ready, then verifies HTTPS through Caddy. Both checks expect a 2xx response from `/` by default. Set `check = { http = "/ready" }` for readiness and `verify = "/live"` for HTTPS if your app uses different paths.

## Everyday use

Run app commands beside `ship.toml`. The app name identifies what you’re replacing on that server. Give each app a unique name.

```sh
ship deploy          # deploy a new commit
ship status          # check the running release and jobs
ship logs -f         # follow application logs
ship logs --failed   # inspect the last failed deployment
ship rollback        # run the previous image with current secrets
```

**Rollback never reverses data changes.** Check that the old code can read the current data first.

From anywhere with SSH access, run `ship status box` to see all apps or `ship logs box:notes -f` to follow one. If SSH disconnects during deployment, check status before retrying. The server can finish without you.

## Add an API

Deploy a second app from its own directory. Keep the frontend at `notes.example.com` and send `/api/notes` to the API as `/notes`:

```toml
app = "notes-api"
server = "box"
domain = "notes.example.com"
path = "/api"
network = "notes"
check = { http = "/ready" }
verify = "/ready"
secrets = ["SIGNING_KEY"]

[env]
LOG_LEVEL = "info"

[labels]
"dev.example.logs" = "notes-api"
```

Use `[env]` for ordinary runtime variables and `[labels]` for Docker container labels. Both take literal strings. Keep secrets out of Git.

Run `ship secret set SIGNING_KEY` and enter one line at the hidden prompt or pipe it on stdin. Deploys and rollbacks use the saved values for declared secrets.

In CI, `ship deploy --secrets-from-env` reads every declared secret from the local environment. Missing or empty values fail before SSH. A successful deploy saves the values on the server for future use.

Trusted apps with `network = "notes"` can call `http://notes-api:8080/notes` directly. Omit `domain` and its routing settings for a private service. A standalone worker can omit `network` too.

## Run a database

In a third directory, use `FROM postgres:18` as the Dockerfile and add this `ship.toml`:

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

Run `ship secret set POSTGRES_PASSWORD`, commit both files and deploy. The API can now reach Postgres at `notes-db:5432`.

A command check runs inside the container and succeeds on exit zero. It works for HTTP apps too. `data` mounts a persistent volume. `stop` sets the graceful shutdown deadline. CPU and memory limits are optional. Each new container can run up to 1,024 processes and threads combined. Set `pids = 2048`, for example, to raise that limit.

Ship builds before stopping anything. Choose `deploy` explicitly when using `data`:

- **`overlap`** (default without `data`) keeps the old release running until the new one passes checks. Both must be safe to run together.
- **`exclusive`** stops the old release first. Use it for single writers, even with external storage. Expect downtime. If startup fails, the app stays stopped by default. Check data compatibility before `ship rollback`.

## Schedule a backup

Include your backup program in the image, declare any storage credentials in `secrets` and append this to `ship.toml`:

```toml
[[jobs]]
name = "backup"
every = "30m"
command = ["/app/backup", "--upload"]
```

Commit and deploy. Ship runs the command inside the database container within the first minute, then every 30 minutes. A job never overlaps itself. `ship deploy` and `ship maintain` wait up to 60 seconds for the server lock. If the wait times out, the operation never starts. Your program must upload a consistent backup off the server and exit nonzero on failure. Test restores.

```sh
ship run backup         # run now and wait
ship logs --job backup  # inspect the latest run
ship status             # check the last success
```

## Maintain the server

Run `ship maintain box` to upgrade packages, remove old Ship images and check apps. Services may restart. Check `ship status box` for free space and pending reboots. Use `ship maintain box --reboot` to allow a reboot and have Ship reconnect and check the apps.

Maintenance exits with an error if the filesystem containing `/var/lib/ship` has less than 5 GB free after cleanup. Check `df -h /var/lib/ship` and `docker system df` on the server. Ship only removes its own images.

See the [operations reference](docs/operations.md) for CI secrets, Docker socket access, networking and recovery.

## Development

Run `go run . --help` or `go build -o ship .`. Rebuild after editing the embedded server scripts. `./check` runs local checks and tests with Go 1.25.1+, Bash and Python 3.12+. No VPS or credentials required.

## Release the CLI

Tag releases `vYYYY.M.N` using the UTC year and month without leading zeros. Start at `0` each month and increment the last number for each release: `v2026.12.0`, `v2026.12.1`, then `v2027.1.0` in January.

Pushing the tag triggers CI to check the code and publish macOS and Linux binaries for arm64 and amd64 with SHA-256 checksums.
