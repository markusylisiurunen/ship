# Ship

Ship verifies the server's SSH host key against `~/.ssh/known_hosts`. Before connecting, add a host key verified through a trusted channel, using `[server-ip]:42817` as the host field. In CI, provision that entry before running Ship. Ship rejects unknown or changed host keys.
