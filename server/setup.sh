#!/data/data/com.termux/files/usr/bin/bash
set -e

echo "=== [1/7] Updating Termux packages ==="
pkg update -y
yes | pkg upgrade -y

echo "=== [2/7] Installing Termux server essentials ==="
pkg install -y openssh tmux proot-distro git curl wget nano htop iproute2

echo "=== [3/7] Installing Ubuntu (proot-distro) ==="
if ! proot-distro list 2>/dev/null | grep -q "ubuntu.*installed" && [ ! -d "$PREFIX/var/lib/proot-distro/installed-rootfs/ubuntu" ]; then
    proot-distro install ubuntu
else
    echo "Ubuntu is already installed."
fi

echo "=== [4/7] Hardening OpenSSH (Key-only auth on port 8022) ==="
mkdir -p ~/.ssh ~/.local/bin "$PREFIX/etc/ssh/sshd_config.d"
chmod 700 ~/.ssh
touch ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys

# Optional: automatically import a public key placed in /sdcard/Download/pc_key.pub
if [ -f /sdcard/Download/pc_key.pub ]; then
    KEY_CONTENT=$(cat /sdcard/Download/pc_key.pub)
    if ! grep -qxF "$KEY_CONTENT" ~/.ssh/authorized_keys; then
        echo "$KEY_CONTENT" >> ~/.ssh/authorized_keys
        echo "Added public key from /sdcard/Download/pc_key.pub to authorized_keys."
    fi
fi

cat > "$PREFIX/etc/ssh/sshd_config.d/server-hardening.conf" << 'EOF'
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitEmptyPasswords no
MaxAuthTries 3
TCPKeepAlive yes
ClientAliveInterval 30
ClientAliveCountMax 3
UseDNS no
EOF

echo "=== [5/7] Creating server-status & watchdog ==="
cat > ~/.local/bin/server-status << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
IP=$(ip -4 addr show wlan0 2>/dev/null | grep -oE 'inet [0-9.]+' | awk '{print $2}')
MEM=$(free -h | awk '/^Mem:/ {print $3 " / " $2}')
DISK=$(df -h /data 2>/dev/null | awk 'NR==2 {print $3 " / " $2 " (" $5 ")"}')
SSHD_STATUS=$(pgrep -x sshd >/dev/null && echo "UP" || echo "DOWN")
UP=$(uptime -p 2>/dev/null || uptime | sed 's/.*up /up /' | cut -d, -f1-2)
echo "=== PocketServer (Android Headless Mode) ==="
echo "IP      : ${IP:-unknown}:8022"
echo "SSHD    : $SSHD_STATUS"
echo "Memory  : $MEM"
echo "Storage : $DISK"
echo "Uptime  : $UP"
echo "Ubuntu  : run 'ubuntu' to enter Ubuntu Linux"
echo "============================================"
EOF
chmod +x ~/.local/bin/server-status

cat > ~/watchdog.sh << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
while true; do
    termux-wake-lock 2>/dev/null || true
    if ! pgrep -x sshd >/dev/null 2>&1; then
        sshd
    fi
    sleep 60
done
EOF
chmod +x ~/watchdog.sh

echo "=== [6/7] Configuring Wake-Lock & Auto-Start (including Termux:Boot) ==="
mkdir -p ~/.termux/boot
cat > ~/start-server.sh << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock 2>/dev/null || true
if ! pgrep -x sshd >/dev/null 2>&1; then
    sshd
fi
if ! pgrep -f "watchdog.sh" >/dev/null 2>&1; then
    nohup ~/watchdog.sh >/dev/null 2>&1 &
fi
EOF
chmod +x ~/start-server.sh
cp ~/start-server.sh ~/.termux/boot/start-server.sh
chmod +x ~/.termux/boot/start-server.sh

cat > ~/.bashrc << 'EOF'
export PATH="$HOME/.local/bin:$PATH"
~/start-server.sh
alias ubuntu='proot-distro login ubuntu'
if [[ $- == *i* ]]; then
    server-status
    if [ -n "$SSH_TTY" ] && [ -z "${SKIP_UBUNTU:-}" ]; then
        echo "Entering Ubuntu Linux (type 'exit' to return to Termux)..."
        proot-distro login ubuntu
    fi
fi
EOF

echo "=== [7/7] Starting SSHD & Watchdog ==="
sshd -t
pkill -x sshd 2>/dev/null || true
sleep 1
~/start-server.sh

echo ""
echo "=========================================="
echo " Hardened PocketServer Setup Complete!"
echo " Port   : 8022 (Key-only auth)"
echo " Ubuntu : run 'ubuntu' after SSH login"
echo "=========================================="
