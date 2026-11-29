#!/usr/bin/env bash
# Installs Docker and starts Ledger Checkup on an Amazon Linux 2023 instance.
# Runs automatically at first boot (from the CloudFormation user data) and is safe to re-run:
#   sudo bash /opt/ledger-checkup/deploy/aws/bootstrap.sh
#
# Settings (all optional, via environment variables):
#   AWS_REGION       region holding the SSM parameters (default: the instance's region)
#   PARAM_PREFIX     SSM path for APP_PASSWORD / LLM_API_KEY / VISION_MODEL / RECEIPT_AI / ALLOW_SIGNUP /
#                    ADMIN_EMAIL / password and email rules (default: /ledger-checkup)
#   DOMAIN           domain for automatic HTTPS. The SSM parameter $PARAM_PREFIX/DOMAIN wins when set
#                    (deploy/aws/set-domain.sh writes it); otherwise none = plain HTTP on port 80
set -euxo pipefail
exec > >(tee -a /var/log/ledger-checkup-bootstrap.log) 2>&1
export HOME="${HOME:-/root}"

APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
PARAM_PREFIX="${PARAM_PREFIX:-/ledger-checkup}"
COMPOSE_VERSION="v2.32.1"
BUILDX_VERSION="v0.19.3"

if [[ -z "${AWS_REGION:-}" ]]; then
  TOKEN=$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 300")
  AWS_REGION=$(curl -fsS -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/placement/region)
fi

# 1 GB swap so the image build fits in a micro instance's memory
if ! swapon --show | grep -q /swapfile; then
  [[ -f /swapfile ]] || { fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile; }
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# Docker plus the compose and buildx plugins (Amazon Linux's docker package ships neither;
# compose cannot build images without buildx). Versions are pinned so boots are repeatable.
dnf install -y docker git
systemctl enable --now docker
case "$(uname -m)" in
  x86_64) ARCH_COMPOSE=x86_64; ARCH_BUILDX=amd64 ;;
  aarch64) ARCH_COMPOSE=aarch64; ARCH_BUILDX=arm64 ;;
  *) echo "Unsupported CPU $(uname -m)"; exit 1 ;;
esac
PLUGINS=/usr/local/lib/docker/cli-plugins
mkdir -p "$PLUGINS"
curl -fsSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-${ARCH_COMPOSE}" \
  -o "$PLUGINS/docker-compose"
curl -fsSL "https://github.com/docker/buildx/releases/download/${BUILDX_VERSION}/buildx-${BUILDX_VERSION}.linux-${ARCH_BUILDX}" \
  -o "$PLUGINS/docker-buildx"
chmod +x "$PLUGINS/docker-compose" "$PLUGINS/docker-buildx"
docker compose version
docker buildx version

# App settings from SSM Parameter Store (secrets never live in Git or the template)
get() {
  aws ssm get-parameter --region "$AWS_REGION" --with-decryption --name "$PARAM_PREFIX/$1" \
    --query Parameter.Value --output text 2>/dev/null || true
}
cd "$APP_DIR"
LLM_BASE_URL_VALUE=$(get LLM_BASE_URL)
LLM_MODEL_VALUE=$(get LLM_MODEL)
DOMAIN_SSM=$(get DOMAIN)
DOMAIN="${DOMAIN_SSM:-${DOMAIN:-}}"
[[ "$DOMAIN" == ":80" || "$DOMAIN" == "none" ]] && DOMAIN=""
SECURE_COOKIES=off
[[ -n "$DOMAIN" ]] && SECURE_COOKIES=on
umask 077
cat > .env <<EOF
APP_PASSWORD=$(get APP_PASSWORD)
LLM_API_KEY=$(get LLM_API_KEY)
LLM_BASE_URL=${LLM_BASE_URL_VALUE:-https://api.groq.com/openai/v1}
LLM_MODEL=${LLM_MODEL_VALUE:-llama-3.3-70b-versatile}
VISION_MODEL=$(get VISION_MODEL)
RECEIPT_AI=$(get RECEIPT_AI)
ALLOW_SIGNUP=$(get ALLOW_SIGNUP)
ADMIN_EMAIL=$(get ADMIN_EMAIL)
ADMIN_PASSWORD_MIN_LENGTH=$(get ADMIN_PASSWORD_MIN_LENGTH)
ADMIN_PASSWORD_NEEDS=$(get ADMIN_PASSWORD_NEEDS)
USER_PASSWORD_MIN_LENGTH=$(get USER_PASSWORD_MIN_LENGTH)
USER_PASSWORD_NEEDS=$(get USER_PASSWORD_NEEDS)
USER_EMAIL_DOMAINS=$(get USER_EMAIL_DOMAINS)
SECURE_COOKIES=$SECURE_COOKIES
DB_PATH=/app/data/ledger_checkup.db
EOF
umask 022
grep -q '^APP_PASSWORD=.\+' .env || echo "WARNING: no APP_PASSWORD found in SSM at $PARAM_PREFIX/APP_PASSWORD; anyone can create the first (owner) account"
grep -q '^ADMIN_EMAIL=.\+' .env || echo "NOTE: no ADMIN_EMAIL in SSM at $PARAM_PREFIX/ADMIN_EMAIL; the first account created is the admin"
mkdir -p data && chown 1000:1000 data

PUBLIC_DOMAIN="$DOMAIN"
export DOMAIN="${DOMAIN:-:80}"
docker compose up -d --build --remove-orphans
docker compose restart caddy   # picks up Caddyfile edits; certificates are kept in the caddy_data volume
docker compose ps
# Ask the app directly (with a domain, Caddy redirects plain http://localhost to https)
app_ok() { docker compose exec -T app python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health')" >/dev/null 2>&1; }
for _ in $(seq 1 30); do app_ok && { echo "Local health check passed"; break; }; sleep 2; done
app_ok || { echo "App did not start"; docker compose logs --tail 50; exit 1; }

if [[ -n "$PUBLIC_DOMAIN" ]]; then
  echo "Getting the HTTPS certificate for $PUBLIC_DOMAIN (first time can take a minute)..."
  for _ in $(seq 1 24); do
    if curl -fsS -o /dev/null --max-time 10 "https://$PUBLIC_DOMAIN/health"; then
      echo "PADLOCK READY: https://$PUBLIC_DOMAIN"; break
    fi
    sleep 5
  done
  curl -fsS -o /dev/null --max-time 10 "https://$PUBLIC_DOMAIN/health" || {
    echo "HTTPS NOT READY YET for $PUBLIC_DOMAIN. Usually the domain does not point at this server yet"
    echo "(DNS can take up to an hour). Caddy keeps retrying on its own. Last proxy log lines:"
    docker compose logs --tail 25 caddy; }
else
  curl -fsS -o /dev/null http://localhost/health || { echo "App did not answer on port 80"; docker compose logs --tail 50; exit 1; }
fi
echo "Ledger Checkup is running."
