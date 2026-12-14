package main

import (
	"archive/tar"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
)

func deploy(fromEnv bool) error {
	archive, err := os.CreateTemp("", "ship-*.tar")
	if err != nil {
		return err
	}
	defer os.Remove(archive.Name())
	defer archive.Close()

	revision, err := snapshot(archive)
	if err != nil {
		return err
	}
	if _, err := archive.Seek(0, io.SeekStart); err != nil {
		return err
	}
	c, err := archiveConfig(archive)
	if err != nil {
		return err
	}
	if _, err := archive.Seek(0, io.SeekStart); err != nil {
		return err
	}
	req := Request{Action: "deploy", App: c.App, Config: c, Revision: revision}
	if fromEnv {
		req.SecretValues, err = secretsFromEnv(c.Secrets)
		if err != nil {
			return err
		}
	}
	return remote(c.Server, req, archive)
}

func secretsFromEnv(keys []string) (map[string]string, error) {
	values := make(map[string]string, len(keys))
	for _, key := range keys {
		value := os.Getenv(key)
		if value == "" {
			return nil, fmt.Errorf("missing or empty environment variable %s", key)
		}
		if err := validateSecret(value); err != nil {
			return nil, fmt.Errorf("%s: %w", key, err)
		}
		values[key] = value
	}
	return values, nil
}

func snapshot(dst io.Writer) (string, error) {
	var revision, changes strings.Builder
	if err := git(&revision, "rev-parse", "--verify", "HEAD^{commit}"); err != nil {
		return "", err
	}
	if err := git(&changes, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none", "--", "."); err != nil {
		return "", err
	}
	if changes.Len() > 0 {
		return "", errors.New("commit or remove changes in this app directory before deploying")
	}
	// Git roots the archive at the current directory, even in a monorepo.
	sha := strings.TrimSpace(revision.String())
	return sha, git(dst, "archive", "--format=tar", sha)
}

func git(dst io.Writer, args ...string) error {
	cmd := exec.Command("git", args...)
	cmd.Stdout = dst
	cmd.Stderr = os.Stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("git %s: %w", args[0], err)
	}
	return nil
}

// Read deployment settings from the exact snapshot sent to the server.
func archiveConfig(r io.Reader) (*Config, error) {
	var config *Config
	var dockerfile bool
	archive := tar.NewReader(r)
	for config == nil || !dockerfile {
		h, err := archive.Next()
		if err == io.EOF {
			return nil, errors.New("commit ship.toml and Dockerfile as regular files in this directory and include both in git archive")
		}
		if err != nil {
			return nil, fmt.Errorf("read git archive: %w", err)
		}
		if h.Typeflag != tar.TypeReg {
			continue
		}
		switch h.Name {
		case "Dockerfile":
			dockerfile = true
		case "ship.toml":
			config, err = readConfig(archive)
			if err != nil {
				return nil, err
			}
		}
	}
	return config, nil
}
