---
target: repository
schedule: "0 8 * * 1,4"
timezone: Europe/Helsinki
notify: true
persona: gpt-6.3-astra-chatgpt-coder
reasoning: medium
---

Maintain one open PR for Ship’s Go dependencies. Use Go’s module tools to update direct and indirect dependencies to the latest compatible stable releases within their current numerical major, including later 0.x releases. Preserve Ship’s minimum Go version and CLI behavior.

Find the bot’s open PR by this exact final-line marker. Continue its branch without rewriting history, bring in the current default branch, and account for review feedback. Otherwise start from the current default branch and open a PR only if there are upgrades to commit.

`<!-- cowork-schedule: dependency-maintenance -->`

Run `go mod tidy`, review `go.mod` and `go.sum`, then run `go mod verify`, `./check` and `go run . --help`. Fix regressions or omit the upgrade that caused them. Commit, push and open or update the PR only after verification passes.

Keep the PR description current with available major upgrades and reasons for omissions. Keep the marker on the final line. Leave GitHub untouched if nothing has changed. Do not merge the PR, tag a release, publish or deploy.
