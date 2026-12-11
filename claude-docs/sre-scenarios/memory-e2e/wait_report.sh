#!/usr/bin/env bash
# wait_report.sh SINCE_ISO [TIMEOUT_S]: wait for a gcp report newer than SINCE to finish; print it.
SINCE=$1; END=$(( $(date +%s) + ${2:-1500} ))
while [ $(date +%s) -lt $END ]; do
  line=$(./inpod.sh report.py latest 1 | grep gcp-microservice-demo)
  ts=$(echo "$line" | python3 -c "import sys,ast;l=sys.stdin.read().strip();d=ast.literal_eval(l) if l else {};print(d.get('timestamp',''),d.get('status',''),d.get('report_id',''))")
  read -r t st id <<<"$ts"
  if [[ -n "$t" && "$t" > "$SINCE" && "$st" != "pending" ]]; then echo "DONE $id $st"; ./inpod.sh report.py "$id"; exit 0; fi
  [[ -n "$t" && "$t" > "$SINCE" ]] && echo "$(date -u +%T) $id $st"
  sleep 30
done
echo TIMEOUT
