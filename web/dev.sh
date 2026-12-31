#!/usr/bin/env bash
# score2video web on this machine, in one command (Linux, macOS, or Git Bash on Windows).
# On Windows, double-click dev.cmd instead (or run "dev.cmd smoke ..."): it keeps the window open.
#
#   ./dev.sh          build if needed, start everything, wait until it answers, create the
#                     first user (only the first time) and open the browser
#   ./dev.sh stop     stop it (projects, files and videos stay)
#   ./dev.sh logs     follow the API and the workers
#   ./dev.sh status   what is running, and the health check
#   ./dev.sh reset    stop it and ERASE the database and the files (asks first)
#   ./dev.sh smoke --email voce@exemplo.com partitura.musicxml audio.mp3 [arte.png]
#                     test everything through the API (smoke.py); keeps the containers' logs
#                     in the results folder when a step fails
set -euo pipefail
HERE="$PWD"  # file paths given to smoke are relative to where you ran it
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

busy_ports() {  # which container holds a port this stack needs, if any
  local p who
  for p in 8000 5432 6379 "${S2V_S3_PORT:-9000}"; do
    who="$(docker ps --filter "publish=$p" --format '{{.Names}}' 2>/dev/null | grep -v '^web-' || true)"
    [ -n "$who" ] && echo "  a porta $p está com o container: $who  (docker stop $who)"
  done
  echo "  se for outro programa: feche-o, ou use outra porta para o storage: S2V_S3_PORT=9100 ./dev.sh"
}

up() {
  need_docker
  say "subindo (a primeira vez demora: monta a imagem com ffmpeg e Verovio)"
  # --remove-orphans: containers of services no longer in the file (the old MinIO on port 9000)
  if ! docker compose up -d --build --remove-orphans; then
    busy_ports
    die "o docker compose up falhou (mensagem acima)"
  fi
  say "esperando a API responder"
  for _ in $(seq 1 90); do
    healthy && break
    sleep 2
  done
  healthy || { docker compose ps; die "a API não respondeu em 3 min; veja ./dev.sh logs"; }
  if ! docker compose exec -T api python -m app.cli has-users; then
    say "primeiro uso: crie o seu usuário"
    read -r -p "e-mail: " email
    # the password is read here: a prompt inside "docker compose exec" can hang in Git Bash
    read -r -s -p "senha (mín. 8 caracteres): " password; echo
    docker compose exec -T -e S2V_NEW_PASSWORD="$password" api python -m app.cli create-user "$email"
  fi
  say "pronto"
  echo "  app:    $URL"
  echo "  storage (S3): http://localhost:9000  (s2v / s2v-dev-secret)"
  echo "  logs:   ./dev.sh logs     parar: ./dev.sh stop"
  open_browser "$URL"
}

pick_python() {
  for py in python3 python py; do
    if command -v "$py" >/dev/null 2>&1 && "$py" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
      echo "$py"; return
    fi
  done
  die "não achei o Python 3.9+ (python, python3 ou py)"
}

smoke() {
  need_docker
  healthy || die "a API não responde: rode ./dev.sh primeiro"
  local py out args=() a
  py="$(pick_python)"
  if [ -z "${S2V_SMOKE_PASSWORD:-}" ]; then  # Python's own prompt does not work in Git Bash
    read -r -s -p "senha do usuário do app: " S2V_SMOKE_PASSWORD; echo
    export S2V_SMOKE_PASSWORD
  fi
  out="$PWD/smoke-$(date +%Y%m%d-%H%M%S)"
  for a in "$@"; do  # paths of existing files become absolute (we are in web/ now)
    if [ -f "$HERE/$a" ]; then args+=("$HERE/$a"); else args+=("$a"); fi
  done
  if "$py" smoke.py --out "$out" "${args[@]}"; then
    say "tudo ok: $out"
  else
    docker compose ps > "$out/compose-ps.txt" 2>&1 || true
    docker compose logs --no-color --tail 400 api worker-fast worker-render > "$out/logs.txt" 2>&1 || true
    say "algo falhou: o relatório e os logs estão em $out (mande relatorio.txt e logs.txt)"
    exit 1
  fi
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
  smoke) shift; smoke "$@" ;;
  -h | --help | help) sed -n '2,13p' "$(basename "$0")" | sed 's/^# \{0,1\}//' ;;
  *) die "comando desconhecido: $1 (use up, stop, logs, status, smoke ou reset)" ;;
esac
