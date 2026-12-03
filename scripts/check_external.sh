#!/bin/sh
# Check from OUTSIDE the server, from an address that is not monobank: /health
# answers over HTTPS, both monobank points are closed (403), the old /payment is not
# open (403 from Cloudflare, or 404 from the gateway).
# Перевірка ЗЗОВНІ, з адреси, що не належить monobank: /health відповідає по HTTPS,
# обидві точки monobank закриті (403), старий /payment не відкритий (403 від
# Cloudflare або 404 від шлюзу).
# Usage / Запуск: check_external.sh https://pay.m16.kyiv.ua
set -eu

BASE=${1:?"Вкажіть адресу, напр. https://pay.m16.kyiv.ua"}

code() {
    curl -s -o /dev/null -m 10 -w '%{http_code}' "$1" || true
}

health=$(code "$BASE/health")
real=$(code "$BASE/monobank/")
test=$(code "$BASE/monobank/test/")
old=$(code "$BASE/payment")
echo "/health: $health (очікується 200)"
echo "/monobank/: $real (очікується 403)"
echo "/monobank/test/: $test (очікується 403)"
echo "/payment: $old (очікується 403 або 404)"
[ "$health" = 200 ] && [ "$real" = 403 ] && [ "$test" = 403 ] &&
    { [ "$old" = 403 ] || [ "$old" = 404 ]; }
