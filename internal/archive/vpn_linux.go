package archive

import (
	"golang.org/x/sys/unix"
	"syscall"
)

// Pin the socket itself. A preflight route check alone would allow fallback
// to the default gateway if the tunnel disappeared between checks.
func bindTailscale(_, _ string, conn syscall.RawConn) error {
	var bindErr error
	if err := conn.Control(func(fd uintptr) {
		bindErr = unix.SetsockoptString(int(fd), unix.SOL_SOCKET, unix.SO_BINDTODEVICE, "tailscale0")
	}); err != nil {
		return err
	}
	return bindErr
}
