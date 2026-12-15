#!/data/data/com.termux/files/usr/bin/env bash
# setup_phone_access.sh — راه‌اندازی دسترسی نگهداری (sshd + تونل معکوس دائمی)
# اجرا: bash setup_phone_access.sh
set -e
PREFIX=${PREFIX:-/data/data/com.termux/files/usr}
export PATH="$PREFIX/bin:$PATH"
export SVDIR="$PREFIX/var/service"

echo "=== [1/6] openssh"
command -v sshd >/dev/null 2>&1 || pkg install -y openssh
command -v sshd >/dev/null 2>&1 && echo "    openssh OK" || { echo "    ❌ نصب openssh ناموفق"; exit 1; }

echo "=== [2/6] مجوز کلید دستیار در sshd گوشی"
mkdir -p "$HOME/.ssh"; chmod 700 "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys"
grep -qF "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBrscpJp+sLOxY1HZgegU90FPHwYty2QQ71IwIktFTuU sandbox-recovery-2026-11-03" "$HOME/.ssh/authorized_keys" || echo "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBrscpJp+sLOxY1HZgegU90FPHwYty2QQ71IwIktFTuU sandbox-recovery-2026-11-03" >> "$HOME/.ssh/authorized_keys"
chmod 600 "$HOME/.ssh/authorized_keys"
echo "    OK"

echo "=== [3/6] کلید تونل (فقط port-forward روی پورت 2299 سرور)"
cat > "$HOME/.ssh/ir_tunnel" <<'KEYEOF'
REDACTED_PRIVATE_KEY  # کلید واقعی در آرشیو محلی
KEYEOF
chmod 600 "$HOME/.ssh/ir_tunnel"
echo "    OK"

echo "=== [4/6] sshd گوشی (پورت 8022)"
sshd 2>/dev/null || true
sleep 1
pgrep -x sshd >/dev/null 2>&1 && echo "    sshd در حال اجرا" || echo "    ⚠️ sshd بالا نیامد"
echo "    HOSTKEY=$(ssh-keygen -lf "$PREFIX/etc/ssh/ssh_host_ed25519_key.pub" 2>/dev/null | awk '{print $2}')"

echo "=== [5/6] سرویس دائمی tunnel + استارت smsfw"
mkdir -p "$SVDIR/tunnel"
cat > "$SVDIR/tunnel/run" <<'RUNEOF'
#!/data/data/com.termux/files/usr/bin/sh
PREFIX=${PREFIX:-/data/data/com.termux/files/usr}
export PATH="$PREFIX/bin:$PATH"
while :; do
  ssh -i "$HOME/.ssh/ir_tunnel" -p 22222 \
    -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 \
    -o ServerAliveInterval=20 -o ServerAliveCountMax=3 \
    -o ExitOnForwardFailure=yes \
    -N -R 127.0.0.1:2299:127.0.0.1:8022 root@109.68.217.76
  sleep 5
done
RUNEOF
chmod +x "$SVDIR/tunnel/run"
pgrep -x runsvdir >/dev/null 2>&1 || { runsvdir "$PREFIX/var/service" >/dev/null 2>&1 & }
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  sv status tunnel >/dev/null 2>&1 && break
  sleep 1
done
sv down tunnel 2>/dev/null || true
sv up tunnel 2>/dev/null || true
sv up smsfw 2>/dev/null || true
sleep 3

echo "=== [6/6] وضعیت + اسکریپت استارت خودکار"
mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/start-services.sh" <<'BOOTEOF'
#!/data/data/com.termux/files/usr/bin/sh
PREFIX=${PREFIX:-/data/data/com.termux/files/usr}
export PATH="$PREFIX/bin:$PATH"
export SVDIR="$PREFIX/var/service"
pgrep -x runsvdir >/dev/null 2>&1 || runsvdir "$PREFIX/var/service" >/dev/null 2>&1 &
sleep 3
sv up smsfw 2>/dev/null
sv up tunnel 2>/dev/null
BOOTEOF
chmod +x "$HOME/.termux/boot/start-services.sh"
echo "    boot script: ~/.termux/boot/start-services.sh نوشته شد"
echo "PHONE_USER=$(whoami)"
echo "  tunnel: $(sv status tunnel 2>/dev/null | head -1)"
echo "  smsfw:  $(sv status smsfw 2>/dev/null | head -1)"
echo
echo "=== DONE ==="
echo "کل خروجی را برای دستیار بفرست (مخصوصاً PHONE_USER و وضعیت سرویس‌ها)"
