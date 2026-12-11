#!/usr/bin/env bash
# api.sh METHOD PATH [JSON]: call the sre-agent through the port-forward as the admin user.
TOKEN=$(cat ${TOKEN_FILE:-/tmp/openchoreo-admin.token})
curl -s -X "$1" "http://localhost:${PORT:-18082}$2" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' ${3:+-d "$3"} -w '\nHTTP %{http_code}\n'
