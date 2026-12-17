package wifi

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"runtime"
	"strings"
	"testing"
)

func TestPhoneKey(t *testing.T) {
	m, r := newManager(t, nil)
	ctx := context.Background()
	boot := m.path("/boot/firmware/glovebox-phone.txt")
	if err := m.ConfigurePhone(ctx); err != nil || m.PhoneEnabled() {
		t.Fatal("phone access must be opt-in", err)
	}
	for _, bad := range []string{"", "short", "line1-and\nline2", " no leading spaces", "no trailing spaces ", strings.Repeat("a", 64)} {
		if err := writePrivate(boot, []byte(bad)); err != nil {
			t.Fatal(err)
		}
		if err := m.ConfigurePhone(ctx); err == nil || m.PhoneEnabled() {
			t.Fatal("accepted invalid key")
		}
	}
	const pass = "sample-password-only"
	if err := writePrivate(boot, []byte("\ufeff"+pass+"\r\n")); err != nil {
		t.Fatal(err)
	}
	if err := m.ConfigurePhone(ctx); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(boot); !os.IsNotExist(err) {
		t.Fatal("boot key remains")
	}
	m.phonePass = ""
	if err := m.ConfigurePhone(ctx); err != nil || !m.PhoneEnabled() {
		t.Fatal("key lost on restart", err)
	}
	m.markJoined()
	if err := m.FinishSetup(); err != nil || !m.wantAP() {
		t.Fatal("AP disabled after setup", err)
	}
	if err := m.startAP(ctx); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(m.connectionFile(APConnection))
	if err != nil || !strings.Contains(string(raw), "key-mgmt=wpa-psk\nproto=rsn;\npsk="+pass+"\n") {
		t.Fatal("missing WPA2 configuration", err)
	}
	for _, path := range []string{m.connectionFile(APConnection), m.flag("phone.key")} {
		if f, err := os.Stat(path); err != nil || (runtime.GOOS != "windows" && f.Mode().Perm() != 0600) {
			t.Fatal("unsafe permissions", path)
		}
	}
	status, _ := json.Marshal(m.Status(ctx))
	if !strings.Contains(string(status), "Glovebox-ABCD-Private") || strings.Contains(string(status)+strings.Join(r.Commands(), " "), pass) {
		t.Fatal("unexpected hotspot name or exposed key")
	}
}

func TestProfileManagement(t *testing.T) {
	ctx := context.Background()
	var fail bool
	m, r := newManager(t, func(cmd string) ([]byte, error) {
		if fail && strings.Contains(cmd, "connection up") {
			return nil, errors.New("radio unavailable")
		}
		return nil, nil
	})
	const home = " Test\\name:5"
	const pass = "sample-password-only"
	if err := WriteClient(m.connectionFile(ClientConnection), home, pass); err != nil {
		t.Fatal(err)
	}
	if res := m.Change(ctx, Change{SSID: "Garage", Action: "save", Hidden: true, Preferred: true}); !res.OK {
		t.Fatal(res)
	}
	list, err := m.Saved()
	if err != nil || len(list) != 2 || list[0] != (Profile{SSID: "Garage", Hidden: true, Preferred: true}) || list[1] != (Profile{SSID: home, Secure: true}) {
		t.Fatal(list, err)
	}
	if res := m.Change(ctx, Change{SSID: "Garage", Action: "connect"}); !res.OK {
		t.Fatal(res)
	}
	fail = true
	for _, ssid := range []string{home, "Third"} {
		if res := m.Join(ctx, ssid, "rejected-password", ""); res.OK {
			t.Fatal("should have rolled back")
		}
	}
	b, _ := os.ReadFile(m.connectionFile(ClientConnection))
	if !strings.Contains(string(b), "psk="+pass+"\n") {
		t.Fatal("lost old password")
	}
	list, _ = m.Saved()
	if len(list) != 2 {
		t.Fatal("failed join left a profile")
	}
	if res := m.Change(ctx, Change{SSID: "Garage", Action: "forget"}); !res.OK {
		t.Fatal(res)
	}
	for _, c := range []Change{{Action: "save", SSID: "a\nb"}, {Action: "save", SSID: m.apSSID()}, {Action: "forget", SSID: "unknown"}, {Action: "connect", SSID: "missing"}, {Action: "join", SSID: strings.Repeat("é", 17)}} {
		if res := m.Change(ctx, c); res.OK {
			t.Fatal("invalid change accepted", c)
		}
	}
	commands := strings.Join(r.Commands(), "\n")
	data, _ := json.Marshal(list)
	if !strings.Contains(commands, "connection delete id "+profileID("Garage")) || strings.Contains(commands+string(data), pass) {
		t.Fatal("incorrect profile selection or leaked password")
	}
}

func TestPhoneBoundary(t *testing.T) {
	app := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(204) })
	for _, tc := range []struct {
		handler            http.Handler
		addr, host, origin string
		want               int
	}{
		{PrivatePortal(app), "192.168.66.3", APAddress, "http://" + APAddress, 204},
		{PrivatePortal(app), "192.168.66.3", APAddress, "https://example.org", 403},
		{PrivatePortal(app), "192.168.66.3", "example.org", "", 403},
		{PrivatePortal(app), "10.0.0.1", APAddress, "", 403},
		{LocalOnly(app), "10.0.0.1", APAddress, "", 403},
		{LocalOnly(app), "127.0.0.1", "localhost", "", 204},
	} {
		req := httptest.NewRequest("POST", "http://"+tc.host+"/api/wifi/saved", nil)
		req.RemoteAddr = tc.addr + ":49000"
		if tc.origin != "" {
			req.Header.Set("Origin", tc.origin)
		}
		rec := httptest.NewRecorder()
		tc.handler.ServeHTTP(rec, req)
		if rec.Code != tc.want {
			t.Errorf("%s %s got %d", tc.addr, tc.origin, rec.Code)
		}
	}
}
