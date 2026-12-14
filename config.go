package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"regexp"
	"strings"

	"github.com/BurntSushi/toml"
)

type Config struct {
	App     string   `toml:"app"`
	Server  string   `toml:"server"`
	Domain  string   `toml:"domain"`
	Path    string   `toml:"path"`
	Network string   `toml:"network"`
	Data    string   `toml:"data"`
	Health  string   `toml:"health"`
	Port    int      `toml:"port"`
	Secrets []string `toml:"secrets"`
}

var (
	configKey  = regexp.MustCompile(`^[a-z]+$`)
	dnsLabel   = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`)
	simplePath = regexp.MustCompile(`^/[a-zA-Z0-9_./~-]*$`)
	secretName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)
)

func localConfig() (*Config, error) {
	f, err := os.Open("ship.toml")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return readConfig(f)
}

func readConfig(r io.Reader) (*Config, error) {
	c := Config{Port: 8080, Health: "/", Secrets: []string{}}
	meta, err := toml.NewDecoder(r).Decode(&c)
	if err != nil {
		return nil, fmt.Errorf("ship.toml: %w", err)
	}
	if keys := meta.Undecoded(); len(keys) > 0 {
		return nil, fmt.Errorf("ship.toml: unknown key %q", keys[0])
	}
	// The decoder also matches struct fields case-insensitively.
	for _, key := range meta.Keys() {
		if !configKey.MatchString(key[0]) {
			return nil, fmt.Errorf("ship.toml: keys must be lowercase: %q", key)
		}
	}
	if err := c.validate(meta); err != nil {
		return nil, fmt.Errorf("ship.toml: %w", err)
	}
	c.Domain = strings.ToLower(c.Domain)
	return &c, nil
}

func (c Config) validate(meta toml.MetaData) error {
	if len(c.App) < 2 || !dnsLabel.MatchString(c.App) {
		return errors.New("app must be a lowercase DNS label of 2 to 63 characters")
	}
	if !destination.MatchString(c.Server) {
		return errors.New("server must be an SSH alias or [user@]host")
	}
	if meta.IsDefined("network") && !dnsLabel.MatchString(c.Network) {
		return errors.New("network must be a lowercase DNS label")
	}
	if meta.IsDefined("domain") && !validDomain(c.Domain) {
		return errors.New("domain must be a hostname such as notes.example.com")
	}
	if c.Domain == "" && c.Network == "" {
		return errors.New("set domain for a public app or network for a private app")
	}
	if meta.IsDefined("path") && (c.Domain == "" || !validSubpath(c.Path)) {
		return errors.New("path requires a domain and a prefix such as /api without a trailing slash")
	}
	if meta.IsDefined("data") && !validSubpath(c.Data) {
		return errors.New("data must be an absolute directory such as /data")
	}
	if c.Port < 1 || c.Port > 65535 {
		return errors.New("port must be between 1 and 65535")
	}
	if c.Health != "/" && !validSubpath(strings.TrimSuffix(c.Health, "/")) {
		return errors.New("health must be an HTTP path such as / or /ready")
	}
	seen := make(map[string]bool)
	for _, key := range c.Secrets {
		if !secretName.MatchString(key) {
			return errors.New("secrets must contain environment variable names")
		}
		if seen[key] {
			return fmt.Errorf("duplicate secret %q", key)
		}
		seen[key] = true
	}
	return nil
}

func validSubpath(s string) bool {
	return s != "/" && simplePath.MatchString(s) && path.Clean(s) == s
}

func validDomain(s string) bool {
	if len(s) > 253 || !strings.Contains(s, ".") {
		return false
	}
	for _, r := range s {
		if r > 127 {
			return false
		}
	}
	parts := strings.Split(strings.ToLower(s), ".")
	for _, part := range parts {
		if !dnsLabel.MatchString(part) {
			return false
		}
	}
	return parts[len(parts)-1][0] >= 'a'
}
