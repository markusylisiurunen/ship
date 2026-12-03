package client

import (
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"github.com/markusylisiurunen/ship/internal/constant"
	"golang.org/x/crypto/ssh"
	"golang.org/x/crypto/ssh/knownhosts"
)

func dialDeploySSH(host, privateKeyPath string) (*ssh.Client, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, fmt.Errorf("find home directory: %w", err)
	}
	knownHostsPath := filepath.Join(home, ".ssh", "known_hosts")
	verifyHostKey, err := knownhosts.New(knownHostsPath)
	if err != nil {
		return nil, fmt.Errorf("load trusted SSH host keys from %q: %w", knownHostsPath, err)
	}

	privateKey, err := os.ReadFile(privateKeyPath)
	if err != nil {
		return nil, fmt.Errorf("read ssh private key %q: %w", privateKeyPath, err)
	}
	signer, err := ssh.ParsePrivateKey(privateKey)
	if err != nil {
		return nil, fmt.Errorf("parse ssh private key: %w", err)
	}

	addr := net.JoinHostPort(host, strconv.Itoa(constant.SSH.Port))
	return ssh.Dial("tcp", addr, &ssh.ClientConfig{
		Auth:            []ssh.AuthMethod{ssh.PublicKeys(signer)},
		HostKeyCallback: verifyHostKey,
		Timeout:         10 * time.Second,
		User:            "deploy",
	})
}
