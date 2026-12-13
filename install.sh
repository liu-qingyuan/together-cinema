#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"
usage() {
 cat <<'HELP'
Together Cinema installer (Docker Engine + Compose v2 required)
Usage: ./install.sh [--network] [--danmaku] [--domain HOST] [--port PORT] [--no-gateway|--gateway] [--check]
       ./install.sh --converter [--converter-memory SIZE] [--converter-cpus N]
  --network       Enable bounded YouTube/dynamic-page extractor (larger image)
  --danmaku       Enable internal danmu_api for external danmaku (fetches the web)
  --domain HOST   Enable HTTPS + shared access password; DNS and ports80/443 required
  --port PORT     Local HTTP port, default8080 (binds127.0.0.1)
  --no-gateway    Serve straight from the Python app, without the Rust entry service
                  (for comparison or rollback); --gateway turns it back on (the default)
  --check         Validate Compose config only; never start containers
  --help          Show this help without Docker or filesystem changes
Secrets are generated once in .env (mode600); media lives in a named Docker volume.
The entry service image is pulled from ghcr.io; the other images are built here.
No sudo, automatic backups, remote shell download, or global prune is performed.
After install, open /admin and enter the printed setup code to claim site settings.
Optional OpenSubtitles search: set the API key, username and password at /admin;
OPENSUBTITLES_* in .env (see .env.example) are only the defaults.
Conversion worker limits default to a recommendation from the Docker host's memory and
CPUs at install time (384m / 0.25 on a 1 GiB / 1-core host). To change them, run
./install.sh --converter and press Enter to keep each shown value, type a new one, or
type "default" for this machine's recommendation.
Only the converter is recreated, and only when no conversion is queued or running.
  --converter-memory SIZE  Set memory without prompting, e.g. 512m, 1g, 1.5g (min 128m)
  --converter-cpus N       Set CPUs without prompting, e.g. 0.5, 1
Both write CONVERTER_MEMORY / CONVERTER_CPUS in .env.
HELP
}
fail() { printf '%s\n' "Error: $*" >&2; exit 1; }
random_hex() {
 token=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
 [ "${#token}" -eq 64 ] || fail 'Cannot obtain secure randomness'
 printf '%s' "$token"
}
set_value() {
 key=$1 value=$2
 awk -v key="$key" -v value="$value" 'BEGIN{found=0} index($0,key "=")==1 {print key "=" value;found=1;next} {print} END{if(!found)print key "=" value}' .env > ".env.tmp.$$"
 chmod 600 ".env.tmp.$$"; mv ".env.tmp.$$" .env
}
get_value() { awk -v key="$1" 'index($0,key "=")==1 {print substr($0,length(key)+2);exit}' .env; }
add_profile() {
 profiles=$(get_value COMPOSE_PROFILES)
 case ",$profiles," in *",$1,"*) ;; *) if [ -n "$profiles" ]; then profiles="$profiles,$1"; else profiles=$1; fi; set_value COMPOSE_PROFILES "$profiles";; esac
}
# Compose's fallback when .env has no value; also the recommendation when the host is unknown.
DEFAULT_MEMORY=384m DEFAULT_CPUS=0.25
# Read the Docker host's memory (bytes) and CPU count, then recommend converter limits:
# a quarter of each, memory 384m..1g in 64m steps, CPUs 0.25..2. Unknown host: 384m / 0.25.
recommend_limits() {
 host_memory='' host_cpus='' host_text='' rec_memory=$DEFAULT_MEMORY rec_cpus=$DEFAULT_CPUS
 info=$(docker info --format '{{.MemTotal}} {{.NCPU}}' 2>/dev/null) || return 0
 set -- $info
 case "${1:-x}:${2:-x}" in *[!0-9:]*) return 0;; esac
 host_memory=$1 host_cpus=$2
 host_text=$(awk -v b="$1" -v c="$2" 'BEGIN{printf "%.1f GiB RAM, %d CPUs",b/1073741824,c}')
 rec_memory=$(awk -v b="$1" 'BEGIN{m=int(b/4/67108864)*64;if(m<384)m=384;if(m>1024)m=1024;print (m==1024?"1g":m "m")}')
 rec_cpus=$(awk -v c="$2" 'BEGIN{v=c/4;if(v<0.25)v=0.25;if(v>2)v=2;s=sprintf("%.2f",v);sub(/0+$/,"",s);sub(/\.$/,"",s);print s}')
}
# Validators set $why and return non-zero for a value Docker or this host cannot take.
check_memory() {
 bytes=$(printf '%s\n' "$1" | awk '/^[0-9]+(\.[0-9]+)?[mMgG]$/ {u=tolower(substr($0,length($0)));printf "%.0f",substr($0,1,length($0)-1)*(u=="g"?1073741824:1048576)}')
 if [ -z "$bytes" ]; then why="Memory must be a size like 384m, 1g or 1.5g, got '$1'"; return 1; fi
 if awk -v b="$bytes" 'BEGIN{exit !(b<134217728)}'; then why="Memory must be at least 128m, got $1"; return 1; fi
 if [ -n "$host_memory" ] && awk -v b="$bytes" -v h="$host_memory" 'BEGIN{exit !(b>h)}'; then why="Memory $1 exceeds the Docker host's memory ($host_text)"; return 1; fi
}
check_cpus() {
 if ! printf '%s\n' "$1" | awk '/^([0-9]+(\.[0-9]*)?|\.[0-9]+)$/ && $0+0>0 {ok=1} END{exit !ok}'; then why="CPUs must be a positive number like 0.25 or 1, got '$1'"; return 1; fi
 if [ -n "$host_cpus" ] && awk -v c="$1" -v h="$host_cpus" 'BEGIN{exit !(c+0>h+0)}'; then why="CPUs $1 exceeds the Docker host's $host_cpus CPU"; return 1; fi
}
# ask LABEL CURRENT DEFAULT CHECK: prompt until CHECK accepts; Enter keeps CURRENT, "default" takes DEFAULT.
ask() {
 hint=''
 if [ -n "$host_text" ]; then
  hint="recommended for this machine: $3 ($host_text)"; [ "$2" = "$3" ] || hint="$hint; type \"default\" to use it"
 elif [ "$2" != "$3" ]; then hint="default $3; type \"default\" to restore it"
 fi
 [ -z "$hint" ] || hint=" ($hint)"
 while :; do
  printf '%s [%s]%s: ' "$1" "$2" "$hint"
  IFS= read -r answer || fail 'No input. Run ./install.sh --converter in a terminal, or pass --converter-memory VALUE and/or --converter-cpus VALUE'
  case "$answer" in '') answer=$2;; default) answer=$3;; esac
  if "$4" "$answer"; then return 0; fi
  printf '%s\n' "$why" >&2
 done
}
converter() {
 [ -f .env ] && [ ! -L .env ] || fail 'No .env yet; run ./install.sh first'
 command -v docker >/dev/null 2>&1 || fail 'Install Docker Engine/Desktop and Compose v2 first; see docs/deployment.md'
 docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2 is required'
 current_memory=$(get_value CONVERTER_MEMORY); current_memory=${current_memory:-$DEFAULT_MEMORY}
 current_cpus=$(get_value CONVERTER_CPUS); current_cpus=${current_cpus:-$DEFAULT_CPUS}
 recommend_limits
 printf '%s\n' "Conversion worker limits: memory $current_memory, CPUs $current_cpus"
 [ -z "$host_text" ] || printf '%s\n' "Docker host: $host_text"
 if [ "$memory_given$cpus_given" = falsefalse ]; then
  ask 'Memory limit' "$current_memory" "$rec_memory" check_memory; memory=$answer
  ask 'CPU cores' "$current_cpus" "$rec_cpus" check_cpus; cpus=$answer
 else
  memory=$current_memory cpus=$current_cpus
  if [ "$memory_given" = true ]; then memory=$memory_arg; [ "$memory" != default ] || memory=$rec_memory; check_memory "$memory" || fail "$why"; fi
  if [ "$cpus_given" = true ]; then cpus=$cpus_arg; [ "$cpus" != default ] || cpus=$rec_cpus; check_cpus "$cpus" || fail "$why"; fi
 fi
 if [ "$memory" = "$current_memory" ] && [ "$cpus" = "$current_cpus" ]; then printf '%s\n' 'Limits unchanged; the converter was not restarted.'; return 0; fi
 mkdir .install.lock 2>/dev/null || fail 'Another install is active, or stale .install.lock remains; inspect before removing it'
 trap 'rm -f ".env.tmp.$$"; rmdir .install.lock 2>/dev/null || true' EXIT HUP INT TERM
 umask 077
 # Recreating the converter would interrupt a conversion, so wait until none is queued or running.
 pending=$(docker compose exec -T watch python -c "import os
from cinema.conversion import PENDING, list_jobs
print(sum(j.get('status') in PENDING for j in list_jobs(os.environ.get('DATA_DIR', '/data'))))") || fail 'Could not check for running conversions (is the stack up? try ./install.sh); nothing changed'
 case "$pending" in 0) ;; *[!0-9]*|'') fail 'Could not check for running conversions; nothing changed';; *) fail "$pending conversion(s) queued or running; nothing changed. Retry when they finish.";; esac
 set_value CONVERTER_MEMORY "$memory"; set_value CONVERTER_CPUS "$cpus"
 docker compose up -d --no-deps --force-recreate converter
 printf '%s\n' "Converter recreated with memory $memory, CPUs $cpus (saved as CONVERTER_MEMORY/CONVERTER_CPUS in .env)."
}
main() {
 network=false danmaku=false domain='' port='' check=false gateway=''
 converter_mode=false memory_given=false cpus_given=false memory_arg='' cpus_arg=''
 while [ "$#" -gt 0 ]; do
  case "$1" in
   --help|-h) usage; return 0;;
   --network) network=true; shift;;
   --danmaku) danmaku=true; shift;;
   --check) check=true; shift;;
   --gateway) gateway=on; shift;;
   --no-gateway) gateway=off; shift;;
   --converter) converter_mode=true; shift;;
   --domain|--port|--converter-memory|--converter-cpus)
    [ "$#" -ge 2 ] || fail "Missing value for $1"
    case "$1" in
     --domain) domain=$2;; --port) port=$2;;
     --converter-memory) converter_mode=true memory_given=true memory_arg=$2;;
     --converter-cpus) converter_mode=true cpus_given=true cpus_arg=$2;;
    esac; shift 2;;
   *) fail "Unknown argument: $1";;
  esac
 done
 if [ "$converter_mode" = true ]; then
  [ "$network$danmaku$check" = falsefalsefalse ] && [ -z "$domain$port$gateway" ] || fail '--converter options cannot be combined with install options'
  converter; return 0
 fi
 if [ -n "$domain" ]; then
  case "$domain" in *[!a-zA-Z0-9.-]*|.*|*.|*..*|-*|*-) fail 'Domain must be a plain DNS hostname, no URL/path/port';; esac
  case "$domain" in *.*) ;; *) fail 'A public hostname is required for automatic HTTPS';; esac
 fi
 if [ -n "$port" ]; then
  case "$port" in *[!0-9]*) fail 'Port must be numeric';; esac
  [ "$port" -gt 0 ] && [ "$port" -le 65535 ] || fail 'Port must be1..65535'
 fi
 command -v docker >/dev/null 2>&1 || fail 'Install Docker Engine/Desktop and Compose v2 first; see docs/deployment.md'
 docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2 is required'
 if [ "$check" = false ]; then docker info >/dev/null 2>&1 || fail 'Docker daemon is unavailable; start Docker and retry'; fi
 mkdir .install.lock 2>/dev/null || fail 'Another install is active, or stale .install.lock remains; inspect before removing it'
 trap 'rm -f ".env.tmp.$$"; rmdir .install.lock 2>/dev/null || true' EXIT HUP INT TERM
 umask 077
 [ ! -L .env ] || fail 'Refusing symlink .env'
 if [ ! -f .env ]; then
  signing=$(random_hex); site=$(random_hex)
  cat > ".env.tmp.$$" <<ENV
WATCH_PASSWORD=$signing
SITE_PASSWORD=$site
HOST_PORT=8080
COOKIE_SECURE=false
CADDY_SITE=
COMPOSE_PROFILES=
RESERVE_BYTES=2147483648
WATCH_TURN_URLS=
WATCH_TURN_SECRET=
OPENSUBTITLES_API_KEY=
OPENSUBTITLES_USERNAME=
OPENSUBTITLES_PASSWORD=
ENV
  mv ".env.tmp.$$" .env
 fi
 chmod 600 .env
 if ! grep -q '^CONVERTER_MEMORY=' .env || ! grep -q '^CONVERTER_CPUS=' .env; then
  recommend_limits
  grep -q '^CONVERTER_MEMORY=' .env || set_value CONVERTER_MEMORY "$rec_memory"
  grep -q '^CONVERTER_CPUS=' .env || set_value CONVERTER_CPUS "$rec_cpus"
 fi
 signing=$(get_value WATCH_PASSWORD); site=$(get_value SITE_PASSWORD)
 case "$signing:$site" in *CHANGE_ME*) fail 'Replace example secrets, or remove an unused example .env and rerun';; esac
 [ "${#signing}" -ge 32 ] && [ "$signing" != CHANGE_ME ] || fail 'WATCH_PASSWORD must be a unique secret, at least32 characters'
 [ "${#site}" -ge 32 ] && [ "$site" != CHANGE_ME ] || fail 'SITE_PASSWORD must be a unique secret, at least32 characters'
 if [ "$network" = true ]; then add_profile network; fi
 if [ "$danmaku" = true ]; then
  if [ -z "$(get_value DANMU_TOKEN)" ]; then token=$(random_hex); set_value DANMU_TOKEN "$token"; fi
  set_value WATCH_DANMU_API_URL "http://danmu:9321/$(get_value DANMU_TOKEN)"
  add_profile danmaku
 fi
 if [ -n "$domain" ]; then set_value CADDY_SITE "$domain"; set_value COOKIE_SECURE true; add_profile https; fi
 if [ -n "$port" ]; then set_value HOST_PORT "$port"; fi
 # Compose reads COMPOSE_FILE from .env: the entry service overlay is on unless switched off.
 if [ "$gateway" = off ]; then set_value COMPOSE_FILE compose.yml
 elif [ "$gateway" = on ] || [ -z "$(get_value COMPOSE_FILE)" ]; then set_value COMPOSE_FILE compose.yml:compose.gateway.yml
 fi
 docker compose config --quiet
 if [ "$check" = true ]; then printf '%s\n' 'Configuration valid; no containers started.'; return 0; fi
 printf '%s\n' "Docker context: $(docker context show)"
 # --remove-orphans: switching the entry service off must free the port it published.
 docker compose up --build --remove-orphans --detach --wait --wait-timeout 180
 domain=$(get_value CADDY_SITE)
 if [ -n "$domain" ]; then
  site_url="https://$domain"
  printf '%s\n' "Ready: $site_url" 'Site login username: cinema' 'Site password: read SITE_PASSWORD from your private .env (never commit/share that file).'
  printf '%s\n' 'DNS must point to this host; allow TCP80/443. Initial certificate issuance may take time.'
 else
  site_url="http://127.0.0.1:$(get_value HOST_PORT)"
  printf '%s\n' "Ready: $site_url" 'Local-only listener. Use --domain HOST for protected public HTTPS.'
 fi
 printf '%s\n' "Site settings: $site_url/admin"
 # Printed only while no administrator has claimed the site; later codes appear in `docker compose logs watch`.
 if ! setup_code=$(docker compose exec -T watch python -m cinema.site_settings); then
  printf '%s\n' 'Could not read the setup code now; find it with: docker compose logs watch'
 elif [ -n "$setup_code" ]; then printf '%s\n' "Setup code (one-time, enter it at /admin): $setup_code"; fi
}
main "$@"
