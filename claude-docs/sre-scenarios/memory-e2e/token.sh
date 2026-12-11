#!/usr/bin/env bash
# Refresh the admin user token (openchoreo-cli auth code + PKCE, driven headlessly). Writes ../user.token.
set -euo pipefail
OUT=${TOKEN_FILE:-/tmp/openchoreo-admin.token}
T=http://thunder.openchoreo.localhost:8080
VALUES=/home/teshan/openchoreo/install/k3d/common/values-thunder.yaml
PASS=$(awk '/username: admin@openchoreo.dev/{f=1} f&&/password:/{gsub(/[" ]/,"",$2);print $2;exit}' "$VALUES")
read -r V C < <(python3 -c "import secrets,hashlib,base64;v=secrets.token_urlsafe(48);print(v,base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b'=').decode())")
RU=http://127.0.0.1:55152/auth-callback
LOC=$(curl -s -o /dev/null -w '%{redirect_url}' "$T/oauth2/authorize?response_type=code&client_id=openchoreo-cli&redirect_uri=$(python3 -c "import urllib.parse;print(urllib.parse.quote('$RU',safe=''))")&scope=openid%20profile%20groups&code_challenge=$C&code_challenge_method=S256&state=x")
AUTH=$(python3 -c "import urllib.parse as u,sys;q=u.parse_qs(u.urlparse(sys.argv[1]).query);print(q['authId'][0],q['executionId'][0])" "$LOC")
read -r AUTHID EXID <<<"$AUTH"
CH=$(curl -s -X POST $T/flow/execute -H 'Content-Type: application/json' -d "{\"executionId\":\"$EXID\",\"inputs\":{}}" | python3 -c "import json,sys;print(json.load(sys.stdin)['challengeToken'])")
AS=$(curl -s -X POST $T/flow/execute -H 'Content-Type: application/json' -d "{\"executionId\":\"$EXID\",\"action\":\"action_001\",\"challengeToken\":\"$CH\",\"inputs\":{\"username\":\"admin@openchoreo.dev\",\"password\":\"$PASS\"}}" | python3 -c "import json,sys;print(json.load(sys.stdin)['assertion'])")
CODE=$(curl -s -X POST $T/oauth2/auth/callback -H 'Content-Type: application/json' -d "{\"authId\":\"$AUTHID\",\"assertion\":\"$AS\"}" | python3 -c "import json,sys,urllib.parse as u;print(u.parse_qs(u.urlparse(json.load(sys.stdin)['redirect_uri']).query)['code'][0])")
curl -s -X POST $T/oauth2/token -d grant_type=authorization_code -d client_id=openchoreo-cli -d "code=$CODE" -d "code_verifier=$V" --data-urlencode "redirect_uri=$RU" | python3 -c "import json,sys;t=json.load(sys.stdin)['access_token'];open('$OUT','w').write(t)"
chmod 600 "$OUT"; echo "token refreshed"
