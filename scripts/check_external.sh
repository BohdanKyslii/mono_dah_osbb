#!/bin/sh
# Check from OUTSIDE the server: /health answers over HTTPS and /payment is
# closed to addresses other than monobank.
# Перевірка ЗЗОВНІ: /health відповідає по HTTPS, а /payment закритий для всіх
# адрес, крім monobank.
# Usage / Запуск: check_external.sh https://domain
set -eu

BASE=${1:?"Вкажіть адресу, напр. https://pay.example.com"}

code() {
    curl -s -o /dev/null -m 10 -w '%{http_code}' "$1" || true
}

health=$(code "$BASE/health")
payment=$(code "$BASE/payment")
echo "/health: $health (очікується 200)"
echo "/payment: $payment (очікується 403)"
[ "$health" = 200 ] && [ "$payment" = 403 ]
