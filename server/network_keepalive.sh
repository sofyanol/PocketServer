#!/data/data/com.termux/files/usr/bin/bash
# Network Keepalive & Latency Monitor
# Periodically probes two endpoints in parallel and writes an atomic JSON status file.
# Useful for preventing aggressive Wi-Fi/carrier idle sleeps and tracking live latency.

INTERVAL=${1:-5}
URL1="${KEEPALIVE_URL_1:-https://1.1.1.1/cdn-cgi/trace}"
URL2="${KEEPALIVE_URL_2:-https://www.google.com/generate_204}"
TMP_DIR="${TMPDIR:-/data/data/com.termux/files/usr/tmp}"
STATUS_FILE="$TMP_DIR/network_status.json"
mkdir -p "$TMP_DIR"

echo "Network Keepalive started (interval=${INTERVAL}s)..."
while true; do
    curl -s -o /dev/null -w "%{http_code}:%{time_total}" --connect-timeout 2 --max-time 4 "$URL1" > "$TMP_DIR/k1" 2>/dev/null &
    p1=$!
    curl -s -o /dev/null -w "%{http_code}:%{time_total}" --connect-timeout 2 --max-time 4 "$URL2" > "$TMP_DIR/k2" 2>/dev/null &
    p2=$!
    wait $p1 $p2 2>/dev/null

    res=$(cat "$TMP_DIR/k2" 2>/dev/null || echo "000:0")
    code="${res%%:*}"
    if [ "$code" = "000" ] || [ -z "$code" ]; then
        res=$(cat "$TMP_DIR/k1" 2>/dev/null || echo "000:0")
        code="${res%%:*}"
    fi
    sec="${res#*:}"
    ms=$(awk -v s="${sec:-0}" 'BEGIN { printf "%.0f", s * 1000 }')
    ts=$(date +%s)
    printf '{"ok":%s,"code":"%s","ms":%s,"ts":%s}\n' \
        "$([ "$code" != "000" ] && [ -n "$code" ] && echo true || echo false)" \
        "${code:-000}" "${ms:-0}" "$ts" > "${STATUS_FILE}.tmp" && mv "${STATUS_FILE}.tmp" "$STATUS_FILE"

    sleep "$INTERVAL"
done
