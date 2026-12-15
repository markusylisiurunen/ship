package main

import (
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path"
	"regexp"
	"strings"
	"time"

	"github.com/BurntSushi/toml"
)

type Config struct {
	App          string            `toml:"app"`
	Server       string            `toml:"server"`
	Domain       string            `toml:"domain"`
	Path         string            `toml:"path"`
	Network      string            `toml:"network"`
	Data         string            `toml:"data"`
	Check        Check             `toml:"check"`
	Verify       string            `toml:"verify"`
	Deploy       string            `toml:"deploy"`
	Rollback     string            `toml:"rollback"`
	Stop         string            `toml:"stop" json:"-"`
	StopSeconds  int64             `toml:"-"`
	Memory       string            `toml:"memory"`
	PIDs         int               `toml:"pids"`
	CPUs         float64           `toml:"cpus"`
	Jobs         []Job             `toml:"jobs"`
	Port         int               `toml:"port"`
	Secrets      []string          `toml:"secrets"`
	Env          map[string]string `toml:"env"`
	Labels       map[string]string `toml:"labels"`
	DockerSocket bool              `toml:"docker_socket"`
}

type Check struct {
	HTTP    string   `toml:"http"`
	Command []string `toml:"command"`
}

type Job struct {
	Name     string   `toml:"name"`
	Every    string   `toml:"every" json:"-"`
	Interval int64    `toml:"-"`
	Command  []string `toml:"command"`
}

var (
	memorySize = regexp.MustCompile(`^[1-9][0-9]*[mg]$`)
	configKey  = regexp.MustCompile(`^[a-z_]+$`)
	dnsLabel   = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`)
	simplePath = regexp.MustCompile(`^/[a-zA-Z0-9_./~-]*$`)
	envName    = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)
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
	c := Config{Port: 8080, PIDs: 1024, Deploy: "overlap", Rollback: "manual", Stop: "10s", Jobs: []Job{}, Secrets: []string{}}
	meta, err := toml.NewDecoder(r).Decode(&c)
	if err != nil {
		return nil, fmt.Errorf("ship.toml: %w", err)
	}
	if keys := meta.Undecoded(); len(keys) > 0 {
		return nil, fmt.Errorf("ship.toml: unknown key %q", keys[0])
	}
	// The decoder also matches struct fields case-insensitively.
	for _, key := range meta.Keys() {
		for i, part := range key {
			if i == 1 && (key[0] == "env" || key[0] == "labels") {
				continue
			}
			if !configKey.MatchString(part) {
				return nil, fmt.Errorf("ship.toml: keys must be lowercase: %q", key)
			}
		}
	}
	if !meta.IsDefined("check") {
		c.Check.HTTP = "/"
	}
	if c.Domain != "" && !meta.IsDefined("verify") {
		c.Verify = "/"
	}
	if err := c.validate(meta); err != nil {
		return nil, fmt.Errorf("ship.toml: %w", err)
	}
	c.Domain = strings.ToLower(c.Domain)
	return &c, nil
}

func (c *Config) validate(meta toml.MetaData) error {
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
	if meta.IsDefined("path") && (c.Domain == "" || !validSubpath(c.Path)) {
		return errors.New("path requires a domain and a prefix such as /api without a trailing slash")
	}
	if meta.IsDefined("data") && !validSubpath(c.Data) {
		return errors.New("data must be an absolute directory such as /data")
	}
	if c.Port < 1 || c.Port > 65535 {
		return errors.New("port must be between 1 and 65535")
	}
	if c.Check.Command != nil {
		if meta.IsDefined("check", "http") || !validCommand(c.Check.Command) {
			return errors.New("check requires either http or a nonempty command")
		}
	} else if !validProbe(c.Check.HTTP) {
		return errors.New("check.http must be an HTTP path such as / or /ready")
	}
	if meta.IsDefined("verify") && (c.Domain == "" || !validProbe(c.Verify)) {
		return errors.New("verify requires a domain and an HTTP path")
	}
	if c.Data != "" && !meta.IsDefined("deploy") {
		return errors.New("choose deploy = 'exclusive' or 'overlap' explicitly when using data")
	}
	if c.Deploy != "overlap" && c.Deploy != "exclusive" {
		return errors.New("deploy must be overlap or exclusive")
	}
	if meta.IsDefined("rollback") && (c.Deploy != "exclusive" || (c.Rollback != "manual" && c.Rollback != "auto")) {
		return errors.New("rollback requires exclusive deployment and must be manual or auto")
	}
	c.StopSeconds = -1
	if c.Stop != "infinite" {
		c.StopSeconds = seconds(c.Stop, time.Second)
		if c.StopSeconds == 0 {
			return errors.New("stop must be infinite or a positive whole number of seconds, e.g. 30s")
		}
	}
	if meta.IsDefined("memory") && !memorySize.MatchString(c.Memory) {
		return errors.New("memory must be a positive size such as 512m or 1g")
	}
	if c.PIDs < 1 {
		return errors.New("pids must be a positive integer")
	}
	if meta.IsDefined("cpus") && (c.CPUs <= 0 || math.IsNaN(c.CPUs) || math.IsInf(c.CPUs, 0)) {
		return errors.New("cpus must be a positive number")
	}
	names := make(map[string]bool)
	for i := range c.Jobs {
		job := &c.Jobs[i]
		if !dnsLabel.MatchString(job.Name) || names[job.Name] {
			return errors.New("job names must be unique lowercase DNS labels")
		}
		names[job.Name] = true
		job.Interval = seconds(job.Every, time.Minute)
		if job.Interval == 0 || !validCommand(job.Command) {
			return fmt.Errorf("job %s requires a whole-minute interval such as 10m and a nonempty command", job.Name)
		}
	}
	if c.DockerSocket && c.Data == "/var/run/docker.sock" {
		return errors.New("data conflicts with docker_socket")
	}
	for key, value := range c.Labels {
		if key == "" || strings.ContainsAny(key, "= \t\n\r\x00") || strings.ContainsRune(value, 0) {
			return fmt.Errorf("invalid Docker label %q", key)
		}
		if strings.HasPrefix(key, "ship.") {
			return errors.New("labels starting with ship. are reserved")
		}
	}
	for key, value := range c.Env {
		if !envName.MatchString(key) || strings.ContainsAny(value, "\r\n\x00") {
			return fmt.Errorf("env requires a variable name and a single-line value for %q", key)
		}
	}
	seen := make(map[string]bool)
	for _, key := range c.Secrets {
		if !envName.MatchString(key) {
			return errors.New("secrets must contain environment variable names")
		}
		if _, ok := c.Env[key]; ok {
			return fmt.Errorf("%q is declared in both env and secrets", key)
		}
		if seen[key] {
			return fmt.Errorf("duplicate secret %q", key)
		}
		seen[key] = true
	}
	return nil
}

func seconds(value string, unit time.Duration) int64 {
	d, err := time.ParseDuration(value)
	if err != nil || d <= 0 || d%unit != 0 {
		return 0
	}
	return int64(d / time.Second)
}

func validCommand(args []string) bool {
	if len(args) == 0 || args[0] == "" {
		return false
	}
	for _, arg := range args {
		if strings.ContainsRune(arg, 0) {
			return false
		}
	}
	return true
}

func validProbe(s string) bool {
	return s == "/" || validSubpath(strings.TrimSuffix(s, "/"))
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
