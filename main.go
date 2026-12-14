package main

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"slices"
	"strings"
	"syscall"
	"unicode/utf8"

	"golang.org/x/term"
)

type Request struct {
	Action       string
	App          string
	Config       *Config
	Revision     string
	SecretValues map[string]string `json:",omitempty"`
	Key          string
	Job          string
	Follow       bool
	Failed       bool
	Reboot       bool
}

const help = `Usage: ship <command>

  setup <server>                   Prepare a fresh Ubuntu server
  maintain <server> [--reboot]     Apply updates and check apps
  deploy [--secrets-from-env]      Deploy Git HEAD, optionally supplying declared secrets
  rollback                         Start the previous release with current secrets
  status [server]                  Check this app or all apps on a server
  logs [server:app] [-f|--failed]  Show logs, follow them or inspect a failed deploy
  run <job>                        Run a job in the current container
  logs --job <job>                 Show output from the latest run
  secret set <key>                 Read a value from a hidden prompt or stdin

Run app commands beside ship.toml. A server is an SSH alias or user@hostname.`

func main() {
	if err := run(os.Args[1:]); err != nil {
		if !errors.Is(err, errReported) {
			fmt.Fprintln(os.Stderr, "ship:", err)
		}
		os.Exit(1)
	}
}

func run(args []string) error {
	if len(args) == 0 || args[0] == "help" || slices.Contains(args, "--help") || slices.Contains(args, "-h") {
		fmt.Println(help)
		return nil
	}
	req := Request{Action: args[0]}
	args = args[1:]
	switch req.Action {
	case "setup":
		if len(args) != 1 {
			return errors.New("usage: ship setup <server>")
		}
		return remote(args[0], req, nil)
	case "maintain":
		args, req.Reboot = takeFlag(args, "--reboot")
		if len(args) != 1 {
			return errors.New("usage: ship maintain <server> [--reboot]")
		}
		return remote(args[0], req, nil)
	case "deploy":
		args, fromEnv := takeFlag(args, "--secrets-from-env")
		if len(args) != 0 {
			return errors.New("usage: ship deploy [--secrets-from-env]")
		}
		return deploy(fromEnv)
	case "rollback":
		if len(args) != 0 {
			return errors.New("usage: ship rollback")
		}
	case "status":
		if len(args) > 1 {
			return errors.New("usage: ship status [server]")
		}
		if len(args) == 1 {
			return remote(args[0], req, nil)
		}
	case "run":
		if len(args) != 1 || !dnsLabel.MatchString(args[0]) {
			return errors.New("usage: ship run <job>")
		}
		req.Job = args[0]
	case "logs":
		if len(args) > 0 && args[0] == "--job" {
			if len(args) != 2 || !dnsLabel.MatchString(args[1]) {
				return errors.New("usage: ship logs --job <job>")
			}
			req.Job = args[1]
			break
		}
		args, req.Follow = takeFlag(args, "-f")
		args, req.Failed = takeFlag(args, "--failed")
		if len(args) > 1 || req.Follow && req.Failed {
			return errors.New("usage: ship logs [server:app] [-f|--failed]")
		}
		if len(args) == 1 {
			server, app, _ := strings.Cut(args[0], ":")
			if !dnsLabel.MatchString(app) {
				return errors.New("usage: ship logs [server:app] [-f|--failed]")
			}
			req.App = app
			return remote(server, req, nil)
		}
	case "secret":
		if len(args) != 2 || args[0] != "set" || !envName.MatchString(args[1]) {
			return errors.New("usage: ship secret set <key> (read the value from stdin)")
		}
		req.Key = args[1]
	default:
		return fmt.Errorf("unknown command %q. Run ship --help for usage", req.Action)
	}

	c, err := localConfig()
	if err != nil {
		return err
	}
	req.App = c.App
	if req.Action == "secret" {
		if !slices.Contains(c.Secrets, req.Key) {
			return fmt.Errorf("add %s to secrets in ship.toml first", req.Key)
		}
		value, err := readSecret(os.Stdin)
		if err != nil {
			return err
		}
		return remote(c.Server, req, bytes.NewReader(value))
	}
	return remote(c.Server, req, nil)
}

func takeFlag(args []string, flag string) ([]string, bool) {
	i := slices.Index(args, flag)
	if i < 0 {
		return args, false
	}
	return slices.Delete(args, i, i+1), true
}

const maxSecretSize = 64 << 10

func validateSecret(value string) error {
	if len(value) == 0 || len(value) > maxSecretSize || strings.ContainsAny(value, "\r\n\x00") || !utf8.ValidString(value) {
		return errors.New("secret must be one nonempty UTF-8 line of at most 64 KiB without NUL bytes")
	}
	return nil
}

func readSecret(in *os.File) ([]byte, error) {
	var value []byte
	var err error
	fd := int(in.Fd())
	if term.IsTerminal(fd) {
		value, err = promptSecret(fd)
	} else {
		value, err = io.ReadAll(io.LimitReader(in, maxSecretSize+3))
		if line, ok := bytes.CutSuffix(value, []byte("\n")); ok {
			value = bytes.TrimSuffix(line, []byte("\r"))
		}
	}
	if err != nil {
		return nil, fmt.Errorf("read secret: %w", err)
	}
	if err := validateSecret(string(value)); err != nil {
		return nil, err
	}
	return value, nil
}

func promptSecret(fd int) ([]byte, error) {
	state, err := term.GetState(fd)
	if err != nil {
		return nil, err
	}
	// ReadPassword cannot restore echo if the process exits on Ctrl-C.
	interrupt := make(chan os.Signal, 1)
	signal.Notify(interrupt, os.Interrupt, syscall.SIGTERM)
	defer close(interrupt)
	defer signal.Stop(interrupt)
	go func() {
		if _, interrupted := <-interrupt; interrupted {
			term.Restore(fd, state)
			fmt.Fprintln(os.Stderr)
			os.Exit(1)
		}
	}()
	fmt.Fprint(os.Stderr, "Value (hidden): ")
	defer fmt.Fprintln(os.Stderr)
	return term.ReadPassword(fd)
}
