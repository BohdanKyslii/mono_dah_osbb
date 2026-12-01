#!/bin/sh
# Install the application and its systemd service. Run as root from the project
# root. nginx and the registry timer are enabled by a person, by hand: the
# server runs other sites.
# Встановлює застосунок і systemd-сервіс. Запускати від root з кореня проєкту.
# nginx і таймер реєстру людина вмикає вручну: на сервері є інші сайти.
set -eu

APP_DIR=/opt/mob_gateway
APP_USER=mobgateway

[ "$(id -u)" -eq 0 ] || { echo "Запустіть від root." >&2; exit 1; }
[ -f mob_gateway.py ] || { echo "Запустіть з кореня проєкту." >&2; exit 1; }

id "$APP_USER" >/dev/null 2>&1 ||
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"

install -d -m 755 "$APP_DIR"
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/data"
install -m 644 mob_gateway.py journal.py dah.py dictionaries.py services.py cancel.py view_payments.py registry.py requirements.txt "$APP_DIR/"
# Backup of the payment journal / Резервна копія журналу платежів
install -d -m 755 "$APP_DIR/scripts"
install -m 755 scripts/backup.sh "$APP_DIR/scripts/"

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

install -m 644 deploy/mob-gateway.service deploy/mob-gateway-registry.service \
    deploy/mob-gateway-registry.timer /etc/systemd/system/
systemctl daemon-reload

echo "Далі вручну: створіть $APP_DIR/.env за .env.example"
echo "(власник root, група $APP_USER, права 640), потім:"
echo "  systemctl enable --now mob-gateway"
echo "  налаштуйте nginx за deploy/nginx-mob-gateway.conf"
