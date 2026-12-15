package main

import (
	"archive/zip"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"time"
)

//go:embed server/*.py server/*.sh
var scripts embed.FS

var errReported = errors.New("server reported failure")

var destination = regexp.MustCompile(`^([a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9_:][a-zA-Z0-9_.:-]*$`)

func ssh(server, command string) *exec.Cmd {
	return exec.Command("ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
		"-oControlPath=none", "-oForwardAgent=no", "-oClearAllForwardings=yes",
		"-oPreferredAuthentications=publickey", "-oConnectTimeout=10",
		"-oServerAliveInterval=15", "--", server, command)
}

// The archive contains only fixed filenames. Keep the Git archive opaque: only
// Docker should unpack application files. A truncated upload has no ZIP index.
func upload(w io.Writer, req Request, input io.Reader) error {
	z := zip.NewWriter(w)
	if err := z.AddFS(scripts); err != nil {
		return err
	}
	meta, err := z.Create("request.json")
	if err != nil {
		return err
	}
	if err := json.NewEncoder(meta).Encode(req); err != nil {
		return err
	}
	if input != nil {
		payload, err := z.Create("input")
		if err != nil {
			return err
		}
		if _, err := io.Copy(payload, input); err != nil {
			return err
		}
	}
	return z.Close()
}

const elevate = `if [ "$(id -u)" = 0 ]; then set --; else set -- sudo -n; fi; exec "$@" `

const receive = elevate + `bash -ec '
	umask 077
	dir=$(mktemp -d /var/tmp/ship.XXXXXXXXXX)
	trap "rm -rf -- $dir" EXIT
	cd "$dir"
	cat > packet.zip
	python3 -I -m zipfile -e packet.zip .
	rm packet.zip
	trap - EXIT
	exec python3 -u server/main.py
'`

func remote(server string, req Request, input io.Reader) error {
	if !destination.MatchString(server) {
		return fmt.Errorf("invalid SSH destination %q", server)
	}
	if req.Action == "setup" {
		return setup(server)
	}
	cmd := ssh(server, receive)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	writeErr := upload(stdin, req, input)
	stdin.Close()
	err = cmd.Wait()
	if err != nil {
		if cmd.ProcessState.ExitCode() == 1 {
			return errReported
		}
		if cmd.ProcessState.ExitCode() == 42 && req.Action == "maintain" && req.Reboot {
			return reconnect(server)
		}
		if cmd.ProcessState.ExitCode() == 255 {
			return fmt.Errorf("SSH to %s failed. Check access with ssh %s, then run ship status %s", server, server, server)
		}
		return fmt.Errorf("%s on %s failed", req.Action, server)
	}
	return writeErr
}

func setup(server string) error {
	body, err := scripts.ReadFile("server/setup.sh")
	if err != nil {
		return err
	}
	baseline, err := scripts.ReadFile("server/baseline.py")
	if err != nil {
		return err
	}
	fmt.Printf("Setting up %s…\n", server)
	cmd := ssh(server, elevate+`flock -n -E 75 /run/ship.lock bash -se -- "${SSH_CONNECTION##* }"`)
	cmd.Stdin = strings.NewReader("configure_daemons() { python3 -I - <<'PYTHON'\n" + string(baseline) + "\nPYTHON\n}\n" + string(body))
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		if cmd.ProcessState != nil && cmd.ProcessState.ExitCode() == 75 {
			return errors.New("another Ship operation is running. Check ship status and retry")
		}
		return fmt.Errorf("setup on %s: %w", server, err)
	}
	check := ssh(server, "true")
	check.Stderr = os.Stderr
	if err := check.Run(); err != nil {
		return fmt.Errorf("could not reconnect after setup. Try ssh %s. If your agent offers multiple keys, set IdentityFile and IdentitiesOnly yes for this host", server)
	}
	fmt.Printf("%s is ready for apps.\n", server)
	return nil
}

func reconnect(server string) error {
	fmt.Println("Waiting for the server to reboot…")
	deadline := time.Now().Add(5 * time.Minute)
	for time.Now().Before(deadline) {
		time.Sleep(5 * time.Second)
		if ssh(server, `test ! -e /run/ship-reboot && systemctl is-active --quiet docker && systemctl is-active --quiet caddy`).Run() == nil {
			return remote(server, Request{Action: "status", Reboot: true}, nil)
		}
	}
	return fmt.Errorf("%s did not become ready in 5 minutes. Check the provider console", server)
}
