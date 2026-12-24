#!/usr/bin/env bash
# score2video web on this machine, in one command (Linux, macOS, or Git Bash on Windows).
#
#   ./dev.sh          build if needed, start everything, wait until it answers, create the
#                     first user (only the first time) and open the browser
#   ./dev.sh stop     stop it (projects, files and videos stay)
#   ./dev.sh logs     follow the API and the workers
#   ./dev.sh status   what is running, and the health check
#   ./dev.sh reset    stop it and ERASE the database and the files (asks first)
set -euo pipefail
cd "$(dirname "$0")"

URL="http://localhost:8000"
HEALTH="$URL/api/health"

say() { printf '\n== %s\n' "$*"; }
die() { printf '\nerro: %s\n' "$*" >&2; exit 1; }

need_docker() {
  command -v docker >/dev/null 2>&1 || die "o Docker não está instalado (Docker Desktop)"
  docker info >/dev/null 2>&1 || die "o Docker não está rodando: abra o Docker Desktop e tente de novo"
}

healthy() { curl -fsS "$HEALTH" 2>/dev/null | grep -q '"status":"ok"'; }

open_browser() {  # best effort: no browser is not an error
  if command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$1" || true  # Windows / WSL
  elif [ "$(uname)" = Darwin ]; then open "$1" || true
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 || true
  fi
}

up() {
  need_docker
  say "subindo (a primeira vez demora: monta a imagem com ffmpeg e Verovio)"
  docker compose up -d --build
  say "esperando a API responder"
  for _ in $(seq 1 90); do
    healthy && break
    sleep 2
  done
  healthy || { docker compose ps; die "a API não respondeu em 3 min; veja ./dev.sh logs"; }
  if ! docker compose exec -T api python -m app.cli has-users; then
    say "primeiro uso: crie o seu usuário"
    read -r -p "e-mail: " email
    docker compose exec api python -m app.cli create-user "$email"
  fi
  say "pronto"
  echo "  app:    $URL"
  echo "  MinIO:  http://localhost:9001  (minioadmin / minioadmin)"
  echo "  logs:   ./dev.sh logs     parar: ./dev.sh stop"
  open_browser "$URL"
}

case "${1:-up}" in
  up | start) up ;;
  stop | down) need_docker; docker compose stop; say "parado (os dados ficam)" ;;
  logs) need_docker; docker compose logs -f --tail 100 api worker-fast worker-render ;;
  status) need_docker; docker compose ps; curl -fsS "$HEALTH" && echo || echo "a API não responde" ;;
  reset)
    need_docker
    read -r -p "Apagar TODOS os projetos, arquivos e vídeos locais? Digite apagar: " ok
    [ "$ok" = "apagar" ] || die "nada foi apagado"
    docker compose down -v
    say "apagado; ./dev.sh sobe tudo do zero"
    ;;
  -h | --help | help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//' ;;
  *) die "comando desconhecido: $1 (use up, stop, logs, status ou reset)" ;;
esac
