package main

import (
	"os"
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
