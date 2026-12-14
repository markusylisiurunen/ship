# Ship

Deploy HTTP apps from Git to one Ubuntu VPS. Each app has a Dockerfile and a `ship.toml`. Ship builds on the server, checks the new release and puts it behind Caddy with automatic HTTPS.

```console
$ ship deploy
notes → box  7c1ad42f
Building on the server…
Built in 3.2s
Checking /…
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

The app must listen on `0.0.0.0:8080` and respond to `GET /` with a 2xx status within 30 seconds. Set `port = 3000` or `health = "/ready"` to change those defaults. Choose a safe readiness check that verifies the dependencies you need before serving traffic. Ship also checks the HTTPS route directly at the origin, bypassing upstream DNS and proxies.

The app name identifies the deployment on this server. Use a unique lowercase DNS label of 2–63 characters. Deploying the same name replaces that app. Reserve those Docker container names and the `ship/` image namespace for Ship. Deleting the local file doesn't delete an app or its data.

## Share a domain or private network

A frontend can own `example.com` and a second app can serve its API:

```toml
app = "notes-api"
server = "box"
domain = "example.com"
path = "/api"
network = "notes"
health = "/ready"
secrets = ["SIGNING_KEY"]
```

- **Browser:** `/api/notes` goes to the API as `/notes`. Other paths go to the frontend. The most specific path prefix wins. Each app deploys independently.
- **Server:** apps with `network = "notes"` share the Docker network `ship-notes`. They call `http://notes-api:8080/notes` directly using the app's listening port. Omit `domain` for a private HTTP service. Use application authentication and group only apps that trust each other. Private callers should reconnect and resolve the name again when a release changes.
- **Other services:** you can attach a separately managed database to `ship-notes` without publishing a host port. Ship creates the network if absent. For a service on the host, `host.docker.internal` maps to the Docker host gateway. The service must listen on a reachable address and the firewall must allow the intended network. Docker-published ports can bypass UFW. Ship publishes its own app ports only on loopback.

## Secrets and persistent data

Run `ship secret set SIGNING_KEY` from the app directory. Enter a single line at the hidden prompt or pipe it on stdin. Ship checks for missing keys before building. It passes only declared secrets to the app as environment variables on the next deploy or rollback. The server stores them in root-only files. Administrators and anyone with Docker access can read them. Keep originals elsewhere.

By default, the old and new processes overlap during a deploy. Ship routes traffic to the new process after its readiness check. A build or readiness failure leaves the live release in place. If two versions cannot safely share an external database, plan compatible migrations before deployment.

For files that must persist, set `data = "/data"`. Ship mounts the app's named Docker volume (for example `ship-notes`) there. Make the directory writable by the runtime user in your image. When both releases use that volume, Ship stops the old process before starting the new one. Expect a short outage. If startup fails, the app stays stopped because the new code may have changed the data.

**Back up data off the server and test restores.** Ship does not manage backups, database migrations or background jobs. Rollback changes code, never data.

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

Ship serializes changes on the server. Once a deploy starts its systemd job it survives an SSH disconnect. Check `ship status box` before retrying. If the job itself was interrupted, the next change recovers unfinished work. After a failed exclusive start, check data compatibility before running `ship rollback` to restart the last good release.

Maintenance can restart services. Only `--reboot` permits a requested reboot, then Ship reconnects and checks the apps. Maintenance keeps current and previous images and never prunes volumes. Monitor disk space, including Docker build cache, and leave enough memory for builds and overlapping releases. Rebuild apps to update their base images.

There is no resident Ship process or laptop inventory. On the host, use `docker ps`, `docker logs notes` and `journalctl -u caddy`. Release records live under `/var/lib/ship/apps/<app>/`. Treat that directory and app logs as sensitive.

## Development

Use Go 1.25.1+, Bash and Python 3.12+ with its standard library. Run `go run . --help` from a fresh checkout. `./check` runs formatting checks, vet, Go tests, shell syntax checks and Python tests without credentials or a VPS. Run a focused test with `go test -run TestConfig` or `PYTHONPATH=server python3 -B -m unittest discover -s tests -k Routing`.

`go build -o ship .` embeds the server scripts. Rebuild after changing them. CI checks pull requests and main. Version tags (`v*`) build macOS and Linux binaries for arm64 and amd64 and publish them with SHA-256 checksums.
