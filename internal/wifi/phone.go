package wifi

import (
	"context"
	"errors"
	"io/fs"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"

	"github.com/lubaxe/glovebox/internal/bootfs"
)

// ConfigurePhone runs before either HTTP listener starts. An invalid credential
// must never silently turn the management network into an open setup AP.
func (m *Manager) ConfigurePhone(ctx context.Context) error {
	boot := m.path("/boot/firmware/glovebox-phone.txt")
	dest := m.flag("phone.key")
	b, err := os.ReadFile(boot)
	importKey := err == nil
	if errors.Is(err, fs.ErrNotExist) {
		b, err = os.ReadFile(dest)
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
	}
	if err != nil {
		return err
	}
	pass := strings.TrimSuffix(strings.TrimSuffix(strings.TrimPrefix(string(b), "\ufeff"), "\n"), "\r")
	if len(pass) < 12 || len(pass) > 63 || strings.TrimSpace(pass) != pass ||
		strings.IndexFunc(pass, func(r rune) bool { return r < 32 || r > 126 }) >= 0 {
		return errors.New("glovebox-phone.txt needs one 12–63 character printable ASCII password without outer spaces")
	}
	if importKey {
		if err := writePrivate(dest, []byte(pass)); err != nil {
			return err
		}
		if err := bootfs.WithWrite(ctx, m.BootWriter, func() error { return os.Remove(boot) }); err != nil {
			return err
		}
	}
	m.phonePass = pass
	return nil
}

func (m *Manager) PhoneEnabled() bool { return m.phonePass != "" }

func writePrivate(name string, data []byte) error {
	dir := filepath.Dir(name)
	if err := os.MkdirAll(dir, 0755); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".glovebox-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(data); err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), name)
}

// PrivatePortal runs only on the AP's address. Keep captive probes out of
// the application and reject cross-origin changes from other browser tabs.
func PrivatePortal(app http.Handler) http.Handler {
	protected := http.NewCrossOriginProtection().Handler(app)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ip, _, _ := net.SplitHostPort(r.RemoteAddr)
		if !strings.HasPrefix(ip, "192.168.66.") {
			http.Error(w, "Join the Glovebox network first", http.StatusForbidden)
			return
		}
		if r.Host != APAddress && r.Host != APAddress+":80" {
			if r.Method == http.MethodGet {
				http.Redirect(w, r, "http://"+APAddress+"/wifi/", http.StatusFound)
			} else {
				http.Error(w, "Use the Glovebox address", http.StatusForbidden)
			}
			return
		}
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Referrer-Policy", "strict-origin-when-cross-origin")
		protected.ServeHTTP(w, r)
	})
}

// LocalOnly protects the regular unauthenticated Glovebox web UI on
// unfamiliar Wi-Fi networks. The separate phone listener still serves it.
func LocalOnly(app http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host, _, _ := net.SplitHostPort(r.RemoteAddr)
		if !net.ParseIP(host).IsLoopback() {
			http.Error(w, "Use the private Glovebox Wi-Fi network", http.StatusForbidden)
			return
		}
		app.ServeHTTP(w, r)
	})
}
