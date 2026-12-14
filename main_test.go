package main

import (
	"os"
	"strings"
	"testing"
)

func TestPipedSecret(t *testing.T) {
	for _, tc := range []struct{ input, want string }{
		{"  key=$1  ", "  key=$1  "},
		{"value\n", "value"},
		{"value\r\n", "value"},
		{"\n", ""},
		{"value\n\n", ""},
		{"one\ntwo", ""},
		{"value\x00", ""},
	} {
		r, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.WriteString(tc.input); err != nil {
			t.Fatal(err)
		}
		w.Close()
		got, err := readSecret(r)
		r.Close()
		if (err != nil) != (tc.want == "") || string(got) != tc.want {
			t.Errorf("input %q: got %q, %v", tc.input, got, err)
		}
	}
}

func TestSecretsFromEnv(t *testing.T) {
	t.Setenv("DEPLOY_KEY", "  $literal=value  ")
	t.Setenv("UNRELATED", "private")
	values, err := secretsFromEnv([]string{"DEPLOY_KEY"})
	if err != nil || len(values) != 1 || values["DEPLOY_KEY"] != "  $literal=value  " {
		t.Fatal("expected only the declared secret, unchanged")
	}
	for _, invalid := range []string{"", "private\nOTHER=value", strings.Repeat("x", maxSecretSize+1)} {
		t.Setenv("SECOND_KEY", invalid)
		values, err := secretsFromEnv([]string{"DEPLOY_KEY", "SECOND_KEY"})
		if values != nil || err == nil || !strings.Contains(err.Error(), "SECOND_KEY") || strings.Contains(err.Error(), "private") {
			t.Fatal("expected rejection naming only the invalid key")
		}
	}
}
