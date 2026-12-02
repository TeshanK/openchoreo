#!/usr/bin/env bash
# Drive traffic through the gcp-microservices-demo frontend so faults show up in logs and metrics.
# Covers home (catalog, currency, cart), product page (recommendation), cart page, and
# every 5th loop an order (checkout -> payment, shipping, email).
set -uo pipefail

FRONTEND_URL="${FRONTEND_URL:-http://http-frontend-development-default-4cc7110c.openchoreoapis.localhost:19080}"
JAR="$(mktemp)"
trap 'rm -f "$JAR"' EXIT

req() { curl -s -o /dev/null -m 10 -b "$JAR" -c "$JAR" -w '%{http_code}' "$@" || echo 000; }

echo "Sending traffic to ${FRONTEND_URL} (Ctrl+C to stop)"
i=0
while true; do
  i=$((i + 1))
  codes="home=$(req "${FRONTEND_URL}/")"
  codes+=" product=$(req "${FRONTEND_URL}/product/OLJCESPC7Z")"
  codes+=" cart=$(req "${FRONTEND_URL}/cart")"
  if (( i % 5 == 0 )); then
    req -X POST "${FRONTEND_URL}/cart" -d product_id=OLJCESPC7Z -d quantity=1 >/dev/null
    codes+=" order=$(req -X POST "${FRONTEND_URL}/cart/checkout" \
      -d email=someone@example.com -d street_address='1600 Amphitheatre Parkway' \
      -d zip_code=94043 -d city='Mountain View' -d state=CA -d country='United States' \
      -d credit_card_number=4432801561520454 -d credit_card_expiration_month=1 \
      -d credit_card_expiration_year=2030 -d credit_card_cvv=672)"
  fi
  echo "$(date +%T) ${codes}"
  sleep 0.5
done
