"""Check kernel Tailscale networking before starting the dedicated SMB listener."""

import ipaddress
import json
from pathlib import Path
import subprocess
import sys


def output(*args):
    return subprocess.check_output(args, text=True, timeout=15).strip()


def check(pi, expected=None):
    if not Path("/dev/net/tun").is_char_device():
        sys.exit("Pass /dev/net/tun through to the LXC and restart it.")
    state = json.loads(output("/usr/bin/tailscale", "status", "--json"))
    if state.get("BackendState") != "Running":
        sys.exit("Sign in to Tailscale on this container first.")
    local = output("/usr/bin/tailscale", "ip", "-4")
    for address in [local, pi]:
        if ipaddress.IPv4Address(address) not in ipaddress.ip_network("100.64.0.0/10"):
            sys.exit("Expected Tailscale IPv4 addresses.")
    if expected is not None and local != expected:
        sys.exit("Container address changed. Update the SMB binding after checking its identity.")
    if not any(pi in peer.get("TailscaleIPs", []) for peer in (state.get("Peer") or {}).values()):
        sys.exit("The specified Pi must be a visible Tailscale peer. Check grants and IP.")
    addresses = json.loads(output("/usr/sbin/ip", "-json", "-4", "addr", "show", "dev", "tailscale0"))
    routes = json.loads(output("/usr/sbin/ip", "-json", "-4", "route", "get", pi))
    if (not any(a["local"] == local for nic in addresses for a in nic["addr_info"])
            or not routes or routes[0].get("dev") != "tailscale0"):
        sys.exit("Expected kernel Tailscale interface and route to the Pi via tailscale0.")
    return local


if __name__ == "__main__":
    print(check(*sys.argv[1:]))
