package client

import (
	"context"
	"fmt"
	"os"

	"github.com/hetznercloud/hcloud-go/v2/hcloud"
	"github.com/urfave/cli/v3"
	"golang.org/x/crypto/ssh"
)

type MachineMaintainAction struct {
	version string
	hetzner *hcloud.Client
	ssh     *ssh.Client
}

func NewMachineMaintainAction(version string) *MachineMaintainAction {
	return &MachineMaintainAction{version: version}
}

func (a *MachineMaintainAction) init(ctx context.Context, cmd *cli.Command) (cleanup func(), initErr error) {
	cleanup = func() {
		if a.ssh != nil {
			a.ssh.Close()
		}
	}

	token := cmd.String("token")
	if token == "" {
		initErr = fmt.Errorf("hetzner API token is required")
		return
	}
	a.hetzner = hcloud.NewClient(hcloud.WithToken(token))

	serverName := cmd.String("name")
	if serverName == "" {
		initErr = fmt.Errorf("server name is required")
		return
	}
	server, _, err := a.hetzner.Server.GetByName(ctx, serverName)
	if err != nil {
		initErr = fmt.Errorf("fetch server %q: %w", serverName, err)
		return
	}
	if server == nil {
		initErr = fmt.Errorf("server %q not found", serverName)
		return
	}

	a.ssh, err = dialDeploySSH(server.PublicNet.IPv4.IP.String(), cmd.String("ssh-private-key"))
	if err != nil {
		initErr = fmt.Errorf("connect to server %q over ssh: %w", serverName, err)
	}

	return
}

func (a *MachineMaintainAction) Action(ctx context.Context, cmd *cli.Command) error {
	// Initialize the Hetzner client and SSH connection
	cleanup, err := a.init(ctx, cmd)
	if err != nil {
		return err
	}
	defer cleanup()

	// Ensure the `agent` binary is on the machine
	var copyErr error
	if a.version == "dev" {
		copyErr = copyDevAgentBinaryToServer(ctx, a.ssh, true)
	} else {
		copyErr = copyVersionedAgentBinaryToServer(ctx, a.ssh, true, a.version)
	}
	if copyErr != nil {
		return fmt.Errorf("ensure agent binary on server: %w", copyErr)
	}

	// Execute the appropriate `agent` command on the machine
	sess, err := a.ssh.NewSession()
	if err != nil {
		return fmt.Errorf("create SSH session for up: %w", err)
	}
	defer sess.Close()
	sess.Stdout = os.Stdout
	sess.Stderr = os.Stderr
	maintainCmd := fmt.Sprintf("sudo /root/.ship/%s/agent maintain", a.version)
	if cmd.Bool("allow-reboot") {
		maintainCmd += " --allow-reboot"
	}
	if err := sess.Run(maintainCmd); err != nil {
		return fmt.Errorf("run agent maintain command %q: %w", maintainCmd, err)
	}

	return nil
}
