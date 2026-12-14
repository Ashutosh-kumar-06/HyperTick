#!/usr/bin/env bash
# Amazon Linux EC2 bootstrap for the Docker app and host-level Nginx gateway.
set -euo pipefail

APP_DIR=/opt/trading-swarm
DOMAIN=quantai01.duckdns.org
REPO_URL="${REPO_URL:-https://github.com/Ashutosh-kumar-06/HyperTick.git}"
CONSUMER_REPLICAS="${CONSUMER_REPLICAS:-5}"

source /etc/os-release
case "${ID:-}" in
  amzn)
    if [[ "${VERSION_ID:-}" == 2023* ]]; then
      dnf install -y docker nginx git curl
    else
      amazon-linux-extras install -y docker
      amazon-linux-extras install -y nginx1
      yum install -y git curl
    fi
    ;;
  *)
    echo "This bootstrap supports Amazon Linux 2 and 2023; found ${PRETTY_NAME:-unknown}." >&2
    exit 1
    ;;
esac

systemctl enable --now docker
systemctl enable nginx

# Amazon Linux repositories do not consistently include the Compose v2 plugin.
if ! docker compose version >/dev/null 2>&1; then
  case "$(uname -m)" in
    x86_64) COMPOSE_ARCH=x86_64 ;;
    aarch64) COMPOSE_ARCH=aarch64 ;;
    *) echo "Unsupported Docker Compose architecture: $(uname -m)" >&2; exit 1 ;;
  esac
  install -d -m 0755 /usr/local/lib/docker/cli-plugins
  curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${COMPOSE_ARCH}" \
    -o /usr/local/lib/docker/cli-plugins/docker-compose
  chmod 0755 /usr/local/lib/docker/cli-plugins/docker-compose
fi
docker compose version

install -d -m 0755 "$APP_DIR"
if [[ ! -d "$APP_DIR/.git" ]]; then
  if [[ -n "$(ls -A "$APP_DIR")" ]]; then
    echo "$APP_DIR exists and is not a Git checkout; refusing to overwrite it." >&2
    exit 1
  fi
  git clone "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"

if [[ ! -f .env ]]; then
  echo "Create $APP_DIR/.env from .env.example, add production secrets, then rerun this script." >&2
  exit 1
fi
if grep -Eq '(<db_password>|replace-with-a-long-random-password)' .env; then
  echo "Replace the example values in $APP_DIR/.env before deployment." >&2
  exit 1
fi

if [[ ! -s "/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" || ! -s "/etc/letsencrypt/live/${DOMAIN}/privkey.pem" ]]; then
  echo "The existing Let's Encrypt certificate for ${DOMAIN} was not found; provision it before running this bootstrap." >&2
  exit 1
fi

install -d -m 0755 /etc/nginx/conf.d
install -m 0644 nginx/default.conf /etc/nginx/conf.d/default.conf
install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
install -m 0755 deploy/ec2/certbot-deploy-hook.sh \
  /etc/letsencrypt/renewal-hooks/deploy/50-hypertick-reload-nginx

# Build Vite's static files into the checked-out frontend directory for host Nginx.
docker run --rm -v "$APP_DIR/frontend:/app" -w /app node:22-alpine sh -c 'npm ci && npm run build'

docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full config --quiet
docker compose -f docker-compose.yml -f docker-compose.cluster.yml --profile full \
  up --build -d --remove-orphans --scale "consumer=${CONSUMER_REPLICAS}"

nginx -t
systemctl restart nginx
echo "HyperTick deployed with ${CONSUMER_REPLICAS} consumer replicas; Nginx runs on the EC2 host."
