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
	if c.Port != 8080 || c.Health != "/" || c.Domain != "notes.example.com" {
		t.Fatalf("unexpected public app settings: %+v", c)
	}
	const private = app + "network = 'product'\n"
	if _, err := readConfig(strings.NewReader(private)); err != nil {
		t.Fatal(err)
	}
	for _, input := range []string{
		app,
		app + `domain = 'notes.example.com:8080'`,
		app + `domain = 'a..example.com'`,
		private + `path = '/api'`,
		public + `path = '/api/'`,
		public + `path = '/api/*'`,
		public + `path = '/{host}'`,
		public + `data = '/files/../data'`,
		public + `health = '//elsewhere'`,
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
