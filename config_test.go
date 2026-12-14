package main

import (
	"strings"
	"testing"
)

func TestConfig(t *testing.T) {
	const app = "app = 'notes'\nserver = 'box'\n"
	const public = app + "domain = 'Notes.Example.com'\n"
	c, err := readConfig(strings.NewReader(public))
	if err != nil {
		t.Fatal(err)
	}
	if c.Port != 8080 || c.Check.HTTP != "/" || c.Domain != "notes.example.com" {
		t.Fatalf("unexpected public app settings: %+v", c)
	}
	const private = app + "network = 'product'\n"
	if _, err := readConfig(strings.NewReader(private)); err != nil {
		t.Fatal(err)
	}
	for _, input := range []string{
		app + `data = "/data"`,
		app + `domain = 'notes.example.com:8080'`,
		app + `domain = 'a..example.com'`,
		private + `path = '/api'`,
		public + `path = '/api/'`,
		public + `path = '/api/*'`,
		public + `path = '/{host}'`,
		public + `data = '/files/../data'`,
		public + `check.http = '//elsewhere'`,
		public + `port = 0`,
		public + `network = 'shared_net'`,
		public + `secrets = ['KEY', 'KEY']`,
		public + `secrets = ['KEY=value']`,
		public + `heath = '/ready'`,
		public + `App = 'other'`,
	} {
		if _, err := readConfig(strings.NewReader(input)); err == nil {
			t.Errorf("accepted invalid ship.toml:\n%s", input)
		}
	}
}

func TestServiceConfig(t *testing.T) {
	const base = "app = 'notes'\nserver = 'box'\n"
	for _, settings := range []string{
		`domain = "notes.example.com"
check = { command = ["/ready"] }
verify = "/live"`,
		`data = "/cache"
deploy = "overlap"
check = { http = "/ready" }`,
		`check.command = ["pg_isready"]
deploy = "exclusive"
rollback = "auto"
memory = "1g"
cpus = 0.5`,
	} {
		c, err := readConfig(strings.NewReader(base + settings + `
stop = "infinite"
[[jobs]]
name = "backup"
every = "10m"
command = ["/backup", "s3"]
`))
		if err != nil {
			t.Fatal(err)
		}
		if c.StopSeconds != -1 || len(c.Jobs) != 1 || c.Jobs[0].Interval != 600 {
			t.Fatalf("unexpected timing: %+v", c)
		}
		if (c.Check.HTTP != "") == (c.Check.Command != nil) {
			t.Fatalf("expected one readiness check: %+v", c.Check)
		}
	}
	for _, settings := range []string{
		`check = { http = "/", command = ["true"] }`,
		`check.command = []`,
		`check = {}`,
		`verify = "/"`,
		`deploy = "rolling"`,
		`stop = "0s"`,
		`cpus = nan`,
		`rollback = "auto"`,
		`jobs = [{name="backup", every="1s", command=["cmd"]}]`,
		`jobs = [{name="x", every="1h", command=["cmd"]}, {name="x", every="1m", command=["cmd"]}]`,
	} {
		if _, err := readConfig(strings.NewReader(base + settings)); err == nil {
			t.Errorf("accepted %s", settings)
		}
	}
}
