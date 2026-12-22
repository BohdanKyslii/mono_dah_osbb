#!/bin/sh
# Install the application and its systemd units. Run as root from the project root.
# It enables and starts nothing and touches no other service: the server runs other
# sites. The service, the timers and the tunnel rule are switched on by a person.
# Встановлює застосунок і systemd-юніти. Запускати від root з кореня проєкту.
# Нічого не вмикає й не запускає та не чіпає інші сервіси: на сервері є інші сайти.
# Сервіс, таймери та правило тунелю вмикає людина.
set -eu

APP_DIR=/opt/mob_gateway
APP_USER=mobgateway
BACKUP_CONFIG=/etc/default/mob-gateway-backup

[ "$(id -u)" -eq 0 ] || { echo "Запустіть від root." >&2; exit 1; }
[ -f mob_gateway.py ] || { echo "Запустіть з кореня проєкту." >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    { echo "Потрібен Python 3.11 або новіший." >&2; exit 1; }

id "$APP_USER" >/dev/null 2>&1 ||
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"

install -d -m 755 "$APP_DIR"
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/data"
# The file for the site / Файл для сайту
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/export"
install -m 644 mob_gateway.py config.py journal.py dah.py dictionaries.py services.py cancel.py site_export.py payers.py view_payments.py registry.py requirements.txt "$APP_DIR/"
# Backup of the payment journal / Резервна копія журналу платежів
install -d -m 755 "$APP_DIR/scripts"
install -m 755 scripts/backup.sh "$APP_DIR/scripts/"

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

install -m 644 deploy/mob-gateway.service deploy/mob-gateway-registry.service \
    deploy/mob-gateway-registry.timer deploy/mob-gateway-backup.service \
    deploy/mob-gateway-backup.timer deploy/mob-gateway-export.service \
    deploy/mob-gateway-export.timer /etc/systemd/system/
# The place of the copies is set by a person; an existing file is never replaced.
# Місце копій задає людина; наявний файл ніколи не замінюється.
if [ ! -f "$BACKUP_CONFIG" ]; then
    cat > "$BACKUP_CONFIG" <<'CONFIG'
# The flash drive for the copies of the payment journal: where it is mounted and
# the directory on it. / Флешка для копій журналу платежів: де змонтована й каталог.
#BACKUP_MOUNT=/media/usb
#BACKUP_DIR=/media/usb/mob_gateway
CONFIG
    chmod 644 "$BACKUP_CONFIG"
fi
systemctl daemon-reload

echo "Далі вручну:"
echo "1. Створіть $APP_DIR/.env за .env.example (власник root, група $APP_USER, права 640)."
echo "2. Заповніть $BACKUP_CONFIG (диск і каталог копій)."
echo "3. systemctl enable --now mob-gateway"
echo "4. Додайте правило з deploy/cloudflared-ingress.example.yml у /etc/cloudflared/config.yml"
echo "   і перезапустіть cloudflared; у Cloudflare дозвольте лише IP monobank (див. README)."
echo "5. systemctl enable --now mob-gateway-backup.timer mob-gateway-registry.timer"
echo "   mob-gateway-export.timer (файл для сайту) вмикайте, коли сайт готовий його читати."
echo "6. З іншого комп'ютера: scripts/check_external.sh https://pay.m16.kyiv.ua"
