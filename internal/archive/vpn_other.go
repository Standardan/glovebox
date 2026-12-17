//go:build !linux

package archive

import (
	"errors"
	"syscall"
)

func bindTailscale(_, _ string, _ syscall.RawConn) error {
	return errors.New("the Tailscale archive lock requires Linux")
}
