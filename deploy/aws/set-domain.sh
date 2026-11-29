#!/usr/bin/env bash
# Turn on HTTPS (the browser padlock) for the live site. Run from AWS CloudShell, inside the
# ledger-checkup folder:
#
#   ./deploy/aws/set-domain.sh us-east-2 free                 # free test address: <ip>.sslip.io
#   ./deploy/aws/set-domain.sh us-east-2 books.example.com    # your own domain
#   ./deploy/aws/set-domain.sh us-east-2 off                  # back to plain http://<ip>
#
# What it does:
#   1. Gives the server a fixed IP address (an Elastic IP) so a domain pointed at it keeps working
#      after a stop/start. Costs the same as the server's current address (free tier covers one).
#   2. For your own domain, shows the IP to enter at your domain seller and waits until it points here.
#   3. Saves the domain in SSM (/ledger-checkup/DOMAIN) and restarts the site with repair.sh. Caddy then
#      gets a free Let's Encrypt certificate, renews it on its own, and redirects http:// to https://.
set -euo pipefail

REGION="${1:-${AWS_REGION:-us-east-1}}"
TARGET="${2:-}"
STACK="${3:-ledger-checkup}"
PREFIX="/ledger-checkup"
DIR="$(cd "$(dirname "$0")" && pwd)"
[[ -n "$TARGET" ]] || { sed -n '2,9p' "$0"; exit 1; }

INSTANCE=$(aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
echo "Server: $INSTANCE ($REGION)"

if [[ "$TARGET" == "off" ]]; then
  aws ssm delete-parameter --region "$REGION" --name "$PREFIX/DOMAIN" 2>/dev/null || true
  echo "Domain removed. Restarting the site on plain HTTP..."
  exec "$DIR/repair.sh" "$REGION" "$STACK"
fi

# 1. Fixed IP address
EIP=$(aws ec2 describe-addresses --region "$REGION" --filters "Name=instance-id,Values=$INSTANCE" \
  --query "Addresses[0].PublicIp" --output text)
if [[ "$EIP" == "None" || -z "$EIP" ]]; then
  echo "Giving the server a fixed IP address (its address changes once, now)..."
  ALLOC=$(aws ec2 allocate-address --region "$REGION" --domain vpc \
    --tag-specifications 'ResourceType=elastic-ip,Tags=[{Key=Name,Value=ledger-checkup}]' \
    --query AllocationId --output text)
  aws ec2 associate-address --region "$REGION" --instance-id "$INSTANCE" --allocation-id "$ALLOC" >/dev/null
  EIP=$(aws ec2 describe-addresses --region "$REGION" --allocation-ids "$ALLOC" --query "Addresses[0].PublicIp" --output text)
fi
echo "Fixed IP address: $EIP"

# 2. Which name
if [[ "$TARGET" == "free" ]]; then
  DOMAIN="${EIP//./-}.sslip.io"
  echo "Free test address: $DOMAIN (sslip.io points it at $EIP automatically, nothing to buy)"
else
  DOMAIN=$(echo "$TARGET" | tr 'A-Z' 'a-z' | sed -E 's#^https?://##; s#/.*$##')
  echo
  echo "At the company where you bought $DOMAIN, open its DNS settings and add this record:"
  echo "    Type: A    Host/Name: (leave empty)    Answer/Value: $EIP"
  echo "(Delete any other A, ALIAS or CNAME records they created for $DOMAIN.)"
  echo
  echo "Waiting until $DOMAIN points at $EIP. Checking every 30 seconds; press Ctrl+C to stop and run this again later."
  for i in $(seq 1 60); do
    GOT=$(dig +short A "$DOMAIN" @1.1.1.1 2>/dev/null | tail -n1 || true)
    [[ -z "$GOT" ]] && GOT=$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk 'NR==1{print $1}' || true)
    if [[ "$GOT" == "$EIP" ]]; then echo "  $DOMAIN points here."; break; fi
    echo "  not yet (currently: ${GOT:-nothing}) ... $((i * 30 / 60)) min"
    sleep 30
  done
  [[ "$GOT" == "$EIP" ]] || { echo "Still not pointing here after 30 minutes. Check the DNS records above, then run this again."; exit 1; }
fi

# 3. Save and restart
aws ssm put-parameter --region "$REGION" --name "$PREFIX/DOMAIN" --type String --overwrite --value "$DOMAIN" >/dev/null
echo "Saved. Restarting the site with HTTPS (5 to 10 minutes)..."
"$DIR/repair.sh" "$REGION" "$STACK"
echo
echo "Your site: https://$DOMAIN"
