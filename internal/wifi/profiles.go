package wifi

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
	"unicode/utf8"
)

// Profile is deliberately secret-free. Only manage keyfiles written by Glovebox.
type Profile struct {
	SSID      string `json:"ssid"`
	Secure    bool   `json:"secure"`
	Hidden    bool   `json:"hidden"`
	Preferred bool   `json:"preferred"`
}

type Change struct {
	Action    string `json:"action"`
	SSID      string `json:"ssid"`
	Password  string `json:"password"`
	Hidden    bool   `json:"hidden"`
	Preferred bool   `json:"preferred"`
}

type storedProfile struct {
	Profile
	id   string
	data []byte
}

func profileID(ssid string) string {
	sum := sha256.Sum256([]byte(ssid))
	return fmt.Sprintf("%s-%x", ClientConnection, sum[:12])
}

func (m *Manager) readProfiles() ([]storedProfile, error) {
	names, err := filepath.Glob(m.connectionFile(ClientConnection + "*"))
	if err != nil {
		return nil, err
	}
	var list []storedProfile
	for _, filename := range names {
		id := strings.TrimSuffix(filepath.Base(filename), ".nmconnection")
		data, err := os.ReadFile(filename)
		if err != nil {
			return nil, errors.New("cannot read saved networks")
		}
		var p Profile
		unescape := strings.NewReplacer("\\\\", "\\", "\\s", " ", "\\t", "\t", "\\n", "\n", "\\r", "\r")
		for _, line := range strings.Split(string(data), "\n") {
			k, v, _ := strings.Cut(line, "=")
			switch k {
			case "ssid":
				p.SSID = unescape.Replace(v)
			case "key-mgmt":
				p.Secure = true
			case "hidden":
				p.Hidden = v == "true"
			case "autoconnect-priority":
				p.Preferred = v == "100"
			}
		}
		if p.SSID != "" && (id == ClientConnection || id == profileID(p.SSID)) &&
			strings.Contains(string(data), "\nid="+id+"\n") {
			list = append(list, storedProfile{p, id, data})
		}
	}
	return list, nil
}

func (m *Manager) Saved() ([]Profile, error) {
	m.profiles.Lock()
	defer m.profiles.Unlock()
	list, err := m.readProfiles()
	if err != nil {
		return nil, err
	}
	profiles := make([]Profile, 0, len(list))
	for _, p := range list {
		profiles = append(profiles, p.Profile)
	}
	sort.Slice(profiles, func(i, j int) bool {
		if profiles[i].Preferred != profiles[j].Preferred {
			return profiles[i].Preferred
		}
		return profiles[i].SSID < profiles[j].SSID
	})
	return profiles, nil
}

// Change serializes edits across the wizard and phone, including the radio handoff.
// The profile name is generated locally, never a browser-supplied path.
func (m *Manager) Change(ctx context.Context, c Change) (res JoinResult) {
	res.SSID = c.SSID
	if !m.profiles.TryLock() {
		res.Error = "Another Wi-Fi change is in progress. Try again shortly."
		return
	}
	defer m.profiles.Unlock()
	defer func() {
		res.At = m.Now()
		if c.Action == "connect" || c.Action == "join" {
			m.mu.Lock()
			m.last = res
			m.mu.Unlock()
		}
	}()
	fail := func(message string) JoinResult { res.Error = message; return res }
	if c.SSID == "" || len(c.SSID) > 32 || !utf8.ValidString(c.SSID) || strings.ContainsAny(c.SSID, "\x00\r\n") {
		return fail("Use a network name of 1 to 32 bytes.")
	}
	if c.SSID == m.apSSID() {
		return fail("Choose a network other than Glovebox.")
	}
	list, err := m.readProfiles()
	if err != nil {
		return fail("Could not read saved networks.")
	}
	id := profileID(c.SSID)
	if len(list) == 0 {
		id = ClientConnection
	}
	var previous []byte
	for _, p := range list {
		if p.SSID == c.SSID {
			id = p.id
			previous = p.data
			break
		}
	}
	ctx, cancel := context.WithTimeout(ctx, 75*time.Second)
	defer cancel()
	filename := m.connectionFile(id)
	switch c.Action {
	case "forget":
		if previous == nil {
			return fail("This network is no longer saved.")
		}
		// NetworkManager removes the keyfile as part of deleting the connection.
		if _, err := m.Runner.Run(ctx, "nmcli", "connection", "delete", "id", id); err != nil {
			return fail("Could not remove the saved network.")
		}
		res.OK = true
		return
	case "connect":
		if previous == nil {
			return fail("This network is no longer saved.")
		}
	case "save", "join":
		if c.Password != "" && (len(c.Password) < 8 || len(c.Password) > 63 || strings.ContainsAny(c.Password, "\x00\r\n")) {
			return fail("Wi-Fi passwords are 8 to 63 characters")
		}
		if len(list) >= 64 && previous == nil {
			return fail("Forget a network before adding another.")
		}
		data := ClientKeyfileFor(m.clientInterface(), c.SSID, c.Password)
		data = strings.Replace(data, "id="+ClientConnection+"\n", "id="+id+"\n", 1)
		if c.Preferred {
			data = strings.Replace(data, "autoconnect=true\n", "autoconnect=true\nautoconnect-priority=100\n", 1)
		}
		if c.Hidden {
			data = strings.Replace(data, "mode=infrastructure\n", "mode=infrastructure\nhidden=true\n", 1)
		}
		if err := writePrivate(filename, []byte(data)); err != nil {
			return fail("Could not write the network profile.")
		}
		if _, err := m.Runner.Run(ctx, "nmcli", "connection", "load", filename); err != nil {
			return fail(m.rollback(filename, previous, "Could not load the network settings."))
		}
		if c.Action == "save" {
			res.OK = true
			return
		}
	default:
		return fail("Unknown Wi-Fi action.")
	}
	if out, err := m.Runner.Run(ctx, "nmcli", "--wait", "45", "connection", "up", id, "ifname", m.clientInterface()); err != nil {
		msg := "Could not connect. Check the password and signal."
		if strings.Contains(string(out), "Secrets were required") {
			msg = "The password was wrong. Please try again."
		}
		if c.Action == "join" {
			msg = m.rollback(filename, previous, msg)
		}
		return fail(msg)
	}
	_, _, res.Address = m.client(ctx)
	res.OK = true
	m.markJoined()
	return
}

func (m *Manager) rollback(filename string, previous []byte, msg string) string {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	var err error
	if previous == nil {
		err = os.Remove(filename)
	} else {
		err = writePrivate(filename, previous)
	}
	if err == nil {
		_, err = m.Runner.Run(ctx, "nmcli", "connection", "reload")
	}
	if err != nil {
		return msg + " Could not restore the previous settings. Check saved networks."
	}
	return msg
}
