package archive

import (
	"github.com/lubaxe/glovebox/internal/config"
	"testing"
)

func TestVPNLock(t *testing.T) {
	c := config.Default().Archive
	c.Type = config.TypeSMB
	c.SMB.Server = "100.90.15.12"
	c.SMB.Username = "test"
	for _, peer := range []string{"", "192.168.0.2", "server.local", "100.90.15.11"} {
		t.Setenv("GLOVEBOX_TAILSCALE_IP", peer)
		if _, err := NewTarget(c, Options{}); err == nil {
			t.Fatal("accepted invalid peer", peer)
		}
	}
	t.Setenv("GLOVEBOX_TAILSCALE_IP", c.SMB.Server)
	target, err := NewTarget(c, Options{})
	if err != nil || !target.(*SMB).vpn {
		t.Fatal("missing VPN lock", err)
	}
	c.CheckAddress = "localhost:445"
	if _, err := NewTarget(c, Options{}); err == nil {
		t.Fatal("allowed probe outside tunnel")
	}
	c.CheckAddress = ""
	c.Type = config.TypeNFS
	if _, err := NewTarget(c, Options{}); err == nil {
		t.Fatal("allowed transport switch")
	}
}

func TestRelayReserve(t *testing.T) {
	const floor = 2 << 30
	if relayFits(1, 1) || relayFits(floor+9, 10) || relayFits(floor, -1) || !relayFits(floor+10, 10) {
		t.Fatal("the staging reserve was calculated incorrectly")
	}
}
