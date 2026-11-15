#!/usr/bin/env bash
# Private WireGuard tunnel between the FaceFree main server (10.77.0.1) and a render server (10.77.0.2, .3, ...).
#
# Step 1, on EACH server (makes this server's key pair once and prints its PUBLIC key; the private key never leaves the server):
#     bash wireguard.sh key
# Step 2, on the MAIN server (once per render server):
#     bash wireguard.sh main <render public key> <render tunnel address, e.g. 10.77.0.2>
# Step 3, on the RENDER server:
#     bash wireguard.sh render <main public key> <main server public IP> <this server's tunnel address, e.g. 10.77.0.2>
# Check:  wg show   and   ping -c 3 10.77.0.1   (from the render server)
set -euo pipefail
PORT=51820
DIR=/etc/wireguard
cmd="${1:-}"

need_wg() {
  command -v wg >/dev/null 2>&1 || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq wireguard-tools; }
  mkdir -p "$DIR" && chmod 700 "$DIR"
  if [ ! -f "$DIR/private.key" ]; then (umask 077; wg genkey > "$DIR/private.key"); fi
  wg pubkey < "$DIR/private.key" > "$DIR/public.key"
}

valid_key() { [[ "$1" =~ ^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw480]=$ ]] || { echo "not a WireGuard public key: $1" >&2; exit 2; }; }
valid_tunnel_ip() { [[ "$1" =~ ^10\.77\.0\.([2-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-4])$ ]] || { echo "tunnel address must be 10.77.0.2 - 10.77.0.254" >&2; exit 2; }; }

case "$cmd" in
  key)
    need_wg
    echo "This server's WireGuard PUBLIC key (safe to share):"
    cat "$DIR/public.key"
    ;;
  main)
    peer_key="${2:?render public key}"; peer_ip="${3:?render tunnel address}"
    valid_key "$peer_key"; valid_tunnel_ip "$peer_ip"
    need_wg
    if [ ! -f "$DIR/wg0.conf" ]; then
      cat > "$DIR/wg0.conf" <<EOF
[Interface]
Address = 10.77.0.1/24
ListenPort = $PORT
PostUp = wg set %i private-key $DIR/private.key
# Postgres and object storage on 10.77.0.1 are for the tunnel only: drop anything else aimed at them
PostUp = iptables -N DOCKER-USER 2>/dev/null || true; iptables -I DOCKER-USER -m conntrack --ctorigdst 10.77.0.1 --ctdir ORIGINAL ! -i %i -j DROP
PostDown = iptables -D DOCKER-USER -m conntrack --ctorigdst 10.77.0.1 --ctdir ORIGINAL ! -i %i -j DROP || true
EOF
      chmod 600 "$DIR/wg0.conf"
    fi
    if ! grep -q "AllowedIPs = $peer_ip/32" "$DIR/wg0.conf"; then
      printf '\n[Peer]\nPublicKey = %s\nAllowedIPs = %s/32\n' "$peer_key" "$peer_ip" >> "$DIR/wg0.conf"
    fi
    if command -v ufw >/dev/null 2>&1 && ufw status | grep -q active; then ufw allow $PORT/udp; ufw allow in on wg0; fi
    systemctl enable wg-quick@wg0 >/dev/null
    systemctl restart wg-quick@wg0
    wg show
    echo "Main side ready. Also allow UDP $PORT in the hPanel firewall if it is on."
    ;;
  render)
    main_key="${2:?main public key}"; main_ip="${3:?main server public IP}"; me="${4:-10.77.0.2}"
    valid_key "$main_key"; valid_tunnel_ip "$me"
    [[ "$main_ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "main server public IP looks wrong: $main_ip" >&2; exit 2; }
    need_wg
    cat > "$DIR/wg0.conf" <<EOF
[Interface]
Address = $me/24
PostUp = wg set %i private-key $DIR/private.key

[Peer]
PublicKey = $main_key
Endpoint = $main_ip:$PORT
AllowedIPs = 10.77.0.1/32
PersistentKeepalive = 25
EOF
    chmod 600 "$DIR/wg0.conf"
    systemctl enable wg-quick@wg0 >/dev/null
    systemctl restart wg-quick@wg0
    sleep 2
    wg show
    ping -c 3 -W 2 10.77.0.1 && echo "Tunnel to the main server works."
    ;;
  *)
    sed -n '2,12p' "$0"; exit 2 ;;
esac
