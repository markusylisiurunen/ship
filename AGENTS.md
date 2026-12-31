# Ship

Ship is a personal deployment tool for one operator running real services. It should take a fresh Ubuntu VPS from any provider, prepare it for production, and keep many independently deployed apps running on it through updates and reboots. Design for someone returning months later with only the app repository and SSH access. They should be able to see what’s running, diagnose a failure and recover with Ship and ordinary Linux tools.

## Design decisions

- Start with the operator’s experience. Sketch the `ship.toml`, command, output and next step when something fails before choosing the implementation. Keep a simple website as easy to deploy as the first example in `README.md`.
- When a command fails, show the underlying error and suggest the simplest safe next step. Suggest the provider console only when the operator cannot recover over SSH.
- Minimize what the operator must understand and maintain over the server’s lifetime. Prefer facilities already on the host. Adding code to make an interrupted deploy safe can be worth it. Adding a service to operate or state to keep on a laptop needs a concrete reason.
- Give apps building blocks they can combine. A web frontend, private API and database can share a server and communicate while each deploys on its own. Ship can schedule a command inside the database container. The app owns the backup procedure, retention and restores.
- Keep independent decisions separate. A public HTTP app can use a command to signal readiness. A worker with no local data may still need exclusive deployment. Whether two versions can run together says nothing about whether old code can safely read data the new version wrote.
- Only the owner’s projects use Ship. Keep one current interface and allow breaking changes when they simplify it. Never treat deployed data as disposable.

## Documentation

Describe Ship as it works today. When behavior changes, rewrite the relevant instructions in place and remove obsolete guidance. Leave version history, comparisons with past releases and changelogs out of the repository docs.

If an existing server needs an upgrade step, briefly explain when it applies, what to do and any risk to access, uptime or data. Keep one current procedure. Remove steps once operators no longer need them.

## Where to start

Read `README.md` for the user experience, deployment contract and checks. The Go CLI validates the committed app snapshot and sends it over OpenSSH. `transport.go` embeds `server/`, so use `go run .` or rebuild after editing a script. `server/main.py` runs on Ubuntu, `release.py` owns release transitions and Docker, and `routes.py` owns the shared Caddy routes.

## CLI releases

Release only when asked, from a clean `main` after `./check` passes. Follow the calendar versioning rules in README.md. Check existing remote tags for the UTC month before choosing the next tag. Pushing the tag publishes the release.

## Deployment safeguards

- Keep ordinary checks local. Setting up, deploying to, maintaining or rebooting a real machine needs explicit permission for that target. Use disposable infrastructure for live tests. Never assume an SSH alias is a test host.
- Treat a lost SSH connection as an unknown outcome. Check server state before retrying. A deploy or job can outlive its caller.
- Respect single-writer constraints. If an exclusive candidate may have changed data, require manual recovery unless the operator explicitly opted into automatic rollback. Rolling back code never rolls back data.
- Keep secrets out of arguments, logs and build contexts. Never prune unowned resources or persistent data. A server may also run services outside Ship.

## Agent setup

`.agents/managed.json` identifies centrally managed skills, prompts, configuration, and the marked sections in this file. Change their sources in the agents repository rather than editing managed content directly. Follow each skill's activation rules. Use `github-workflow` for Git and GitHub work.

`.cowork/scripts/` is repo-owned. Keep lifecycle hooks safe for dirty, non-default worktrees and preserve Git state. Do not add recurring schedules unless requested.
