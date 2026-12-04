#!/usr/bin/env bash
# =====================================================================
# WebCFTV - instalação automatizada para Debian 13 (Trixie) ou posterior
#
# Idempotente: pode ser executado novamente para atualizar o código,
# dependências e configurações sem perder dados, segredos ou streams.
#
# Uso direto da internet (baixa o repositório automaticamente):
#   curl -fsSL https://raw.githubusercontent.com/efbecker/opencftvweb/main/install.sh | sudo bash
#   curl -fsSL https://raw.githubusercontent.com/efbecker/opencftvweb/main/install.sh | \
#       sudo WEBCFTV_DOMAIN=cftv.empresa.local bash
#
# Uso a partir de um clone do repositório (como root):
#   ./install.sh
#   WEBCFTV_DOMAIN=cftv.empresa.local ./install.sh
#   GO2RTC_VERSION=1.9.13 ./install.sh          # fixa a versão do go2rtc
#
# Variáveis opcionais:
#   WEBCFTV_REPO          repositório GitHub de origem (padrão: efbecker/opencftvweb)
#   WEBCFTV_REF           branch ou tag a instalar via curl (padrão: main)
#   WEBCFTV_DOMAIN        nome do site (padrão: hostname -f)
#   WEBCFTV_ADMIN_USER    login do administrador inicial (padrão: admin)
#   WEBCFTV_API_WORKERS   processos do uvicorn (padrão: 2)
#   GO2RTC_VERSION        versão do go2rtc (padrão: latest)
#   SKIP_OS_CHECK=1       ignora a verificação de versão do Debian
# =====================================================================
set -Eeuo pipefail

# Todo o script fica dentro de main(), chamada só na última linha: se o download
# via "curl | bash" for interrompido no meio, nada é executado pela metade.
main() {

WEBCFTV_REPO="${WEBCFTV_REPO:-efbecker/opencftvweb}"
WEBCFTV_REF="${WEBCFTV_REF:-main}"

# ---------------------------------------------------------------------
# Bootstrap: executado via pipe (curl | bash) ou fora do repositório,
# baixa o código-fonte e reexecuta o instalador a partir dele.
# ---------------------------------------------------------------------
SRC_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
    SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
if [[ -z "$SRC_DIR" || ! -f "$SRC_DIR/backend/app/main.py" ]]; then
    [[ $EUID -eq 0 ]] || { echo "ERRO: execute como root (… | sudo bash)" >&2; exit 1; }
    if ! command -v curl >/dev/null || ! command -v tar >/dev/null; then
        apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates tar >/dev/null
    fi
    BOOT_DIR="$(mktemp -d /tmp/webcftv-install.XXXXXX)"
    TARBALL="https://codeload.github.com/${WEBCFTV_REPO}/tar.gz/${WEBCFTV_REF}"
    echo "==> Baixando ${WEBCFTV_REPO}@${WEBCFTV_REF}…"
    curl -fsSL --retry 3 "$TARBALL" | tar -xz -C "$BOOT_DIR" --strip-components=1 \
        || { echo "ERRO: falha ao baixar $TARBALL" >&2; exit 1; }
    [[ -f "$BOOT_DIR/install.sh" && -f "$BOOT_DIR/backend/app/main.py" ]] \
        || { echo "ERRO: pacote baixado não contém o WebCFTV" >&2; exit 1; }
    # stdin vira /dev/null: o script original chegou pelo pipe e não deve ser consumido por apt/psql
    WEBCFTV_BOOTSTRAP_DIR="$BOOT_DIR" exec bash "$BOOT_DIR/install.sh" "$@" </dev/null
fi
APP_DIR=/opt/webcftv
WWW_DIR=/var/www/webcftv
ETC_DIR=/etc/webcftv
ENV_FILE=$ETC_DIR/webcftv.env
SSL_DIR=$ETC_DIR/ssl
APP_USER=webcftv
DB_NAME=webcftv
DB_USER=webcftv

DOMAIN="${WEBCFTV_DOMAIN:-$(hostname -f 2>/dev/null || hostname)}"
ADMIN_USER="${WEBCFTV_ADMIN_USER:-admin}"
API_WORKERS="${WEBCFTV_API_WORKERS:-2}"
GO2RTC_VERSION="${GO2RTC_VERSION:-latest}"

c_info=$'\e[1;34m'; c_ok=$'\e[1;32m'; c_warn=$'\e[1;33m'; c_err=$'\e[1;31m'; c_off=$'\e[0m'
log()  { echo "${c_info}==>${c_off} $*"; }
ok()   { echo "${c_ok}  ✓${c_off} $*"; }
warn() { echo "${c_warn}  !${c_off} $*"; }
die()  { echo "${c_err}ERRO:${c_off} $*" >&2; exit 1; }
trap 'die "falha na linha $LINENO (comando: $BASH_COMMAND)"' ERR

# ---------------------------------------------------------------------
# 0. Pré-requisitos
# ---------------------------------------------------------------------
[[ $EUID -eq 0 ]] || die "execute como root (sudo ./install.sh)"
[[ -f "$SRC_DIR/backend/app/main.py" && -f "$SRC_DIR/db/schema.sql" ]] || die "execute a partir da raiz do repositório"

if [[ "${SKIP_OS_CHECK:-0}" != "1" ]]; then
    . /etc/os-release
    [[ "${ID:-}" == "debian" ]] || die "sistema não suportado: ${PRETTY_NAME:-?} (use SKIP_OS_CHECK=1 por sua conta e risco)"
    major="${VERSION_ID%%.*}"
    if [[ -n "$major" ]]; then
        (( major >= 13 )) || die "requer Debian 13 (Trixie) ou posterior; encontrado: $PRETTY_NAME"
    else
        # testing/sid não têm VERSION_ID
        [[ "${VERSION_CODENAME:-}" =~ ^(trixie|forky|duke|sid)$ ]] || die "versão do Debian não reconhecida: $PRETTY_NAME"
    fi
    ok "Sistema: $PRETTY_NAME"
fi

case "$(dpkg --print-architecture)" in
    amd64) G2_ARCH=amd64 ;;
    arm64) G2_ARCH=arm64 ;;
    armhf) G2_ARCH=arm ;;
    i386)  G2_ARCH=i386 ;;
    *) die "arquitetura não suportada: $(dpkg --print-architecture)" ;;
esac

# ---------------------------------------------------------------------
# 1. Pacotes
# ---------------------------------------------------------------------
log "Instalando pacotes (apt)…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
    apache2 postgresql postgresql-contrib \
    python3 python3-venv python3-pip python3-dev build-essential libpq-dev \
    ffmpeg curl ca-certificates openssl ssl-cert rsync iproute2 >/dev/null
ok "Pacotes instalados"

# ---------------------------------------------------------------------
# 2. Usuário e diretórios
# ---------------------------------------------------------------------
log "Criando usuário e diretórios…"
if ! id "$APP_USER" &>/dev/null; then
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
    ok "Usuário de sistema '$APP_USER' criado"
fi
install -d -m 0755 -o root -g root "$APP_DIR" "$APP_DIR/backend" "$APP_DIR/db" "$WWW_DIR"
install -d -m 0750 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/media" "$APP_DIR/exports"
install -d -m 0750 -o root -g "$APP_USER" "$ETC_DIR"
install -d -m 0750 -o root -g root "$SSL_DIR"
# spool do auxiliar de HTTPS: a API (sem privilégios) deixa pedidos aqui; o systemd aciona o webcftv-tls (root)
install -d -m 0755 -o root -g root /var/lib/webcftv
install -d -m 0700 -o "$APP_USER" -g "$APP_USER" /var/lib/webcftv/tls

# ---------------------------------------------------------------------
# 3. Código (backend + frontend)
# ---------------------------------------------------------------------
log "Copiando backend e frontend…"
rsync -a --delete --exclude '__pycache__' --exclude 'tests' --exclude '.pytest_cache' \
    "$SRC_DIR/backend/" "$APP_DIR/backend/"
install -m 0644 "$SRC_DIR/db/schema.sql" "$APP_DIR/db/schema.sql"
rsync -a --delete "$SRC_DIR/frontend/" "$WWW_DIR/"
chown -R root:root "$APP_DIR/backend" "$WWW_DIR"
find "$WWW_DIR" -type d -exec chmod 0755 {} + ; find "$WWW_DIR" -type f -exec chmod 0644 {} +
ok "Arquivos em $APP_DIR e $WWW_DIR"

log "Preparando ambiente Python (venv)…"
[[ -x "$APP_DIR/venv/bin/python" ]] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip wheel
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/backend/requirements.txt"
ok "Dependências Python instaladas"

# ---------------------------------------------------------------------
# 4. Segredos / arquivo de ambiente (gerados só na primeira vez)
# ---------------------------------------------------------------------
log "Configurando $ENV_FILE…"
get_env() { [[ -f "$ENV_FILE" ]] && grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- || true; }
set_env() {
    local key=$1 val=$2
    if grep -qE "^$key=" "$ENV_FILE" 2>/dev/null; then
        sed -i "s|^$key=.*|$key=$val|" "$ENV_FILE"
    else
        echo "$key=$val" >> "$ENV_FILE"
    fi
}
touch "$ENV_FILE"
DB_PASS="$(get_env WEBCFTV_DB_PASSWORD)"
[[ -n "$DB_PASS" ]] || DB_PASS="$(openssl rand -hex 24)"
[[ -n "$(get_env WEBCFTV_JWT_SECRET)" ]] || set_env WEBCFTV_JWT_SECRET "$(openssl rand -base64 48 | tr -d '\n/+=' | cut -c1-64)"
if [[ -z "$(get_env WEBCFTV_FERNET_KEY)" ]]; then
    set_env WEBCFTV_FERNET_KEY "$("$APP_DIR/venv/bin/python" -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')"
    warn "Chave Fernet gerada. FAÇA BACKUP de $ENV_FILE: sem ela as senhas dos NVRs não podem ser lidas."
fi
set_env WEBCFTV_DB_PASSWORD "$DB_PASS"
set_env WEBCFTV_DATABASE_URL "postgresql://$DB_USER:$DB_PASS@127.0.0.1:5432/$DB_NAME"
set_env WEBCFTV_GO2RTC_URL "http://127.0.0.1:1984"
set_env WEBCFTV_EXPORT_DIR "$APP_DIR/exports"
set_env WEBCFTV_API_WORKERS "$API_WORKERS"
[[ -n "$(get_env WEBCFTV_COOKIE_SECURE)" ]] || set_env WEBCFTV_COOKIE_SECURE "true"
chown root:"$APP_USER" "$ENV_FILE"
chmod 0640 "$ENV_FILE"
ok "Segredos preservados/gerados"

# ---------------------------------------------------------------------
# 5. PostgreSQL
# ---------------------------------------------------------------------
log "Configurando PostgreSQL…"
cd /tmp  # evita avisos "could not change directory" do usuário postgres
systemctl enable --now postgresql >/dev/null
for _ in $(seq 1 30); do runuser -u postgres -- pg_isready -q && break; sleep 1; done
psql_su() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -qtA "$@"; }
if [[ "$(psql_su -c "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'")" != "1" ]]; then
    psql_su -c "CREATE ROLE $DB_USER LOGIN PASSWORD '$DB_PASS'"
    ok "Role '$DB_USER' criada"
else
    psql_su -c "ALTER ROLE $DB_USER WITH LOGIN PASSWORD '$DB_PASS'"
fi
if [[ "$(psql_su -c "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'")" != "1" ]]; then
    psql_su -c "CREATE DATABASE $DB_NAME OWNER $DB_USER ENCODING 'UTF8' TEMPLATE template0"
    ok "Banco '$DB_NAME' criado"
fi
run_app() { (cd "$APP_DIR/backend" && set -a && . "$ENV_FILE" && set +a && runuser -u "$APP_USER" -- "$APP_DIR/venv/bin/python" -m "$@"); }
run_app app.cli init-db --schema "$APP_DIR/db/schema.sql" >/dev/null
ok "Schema aplicado"

ADMIN_NOTE=""
if [[ "$(psql_su -d "$DB_NAME" -c "SELECT count(*) FROM users")" == "0" ]]; then
    out="$(run_app app.cli create-admin --username "$ADMIN_USER")"
    pw="$(sed -n 's/^senha temporária: //p' <<<"$out")"
    umask 077
    printf 'Usuário: %s\nSenha temporária: %s\n(troca obrigatória no primeiro acesso)\n' "$ADMIN_USER" "$pw" > /root/webcftv-admin.txt
    ADMIN_NOTE="Usuário: $ADMIN_USER | Senha temporária: $pw (também salva em /root/webcftv-admin.txt)"
    ok "Administrador inicial criado"
fi

# ---------------------------------------------------------------------
# 6. go2rtc (media gateway)
# ---------------------------------------------------------------------
log "Instalando go2rtc ($GO2RTC_VERSION, $G2_ARCH)…"
G2_BIN="$APP_DIR/media/go2rtc"
if [[ "$GO2RTC_VERSION" == "latest" ]]; then
    G2_URL="https://github.com/AlexxIT/go2rtc/releases/latest/download/go2rtc_linux_${G2_ARCH}"
else
    G2_URL="https://github.com/AlexxIT/go2rtc/releases/download/v${GO2RTC_VERSION#v}/go2rtc_linux_${G2_ARCH}"
fi
need_dl=1
if [[ -x "$G2_BIN" && "$GO2RTC_VERSION" != "latest" ]]; then
    "$G2_BIN" -version 2>/dev/null | grep -q "version ${GO2RTC_VERSION#v} " && need_dl=0
fi
if [[ $need_dl == 1 ]]; then
    tmp="$(mktemp)"
    curl -fsSL --retry 3 -o "$tmp" "$G2_URL" || die "falha ao baixar $G2_URL"
    install -m 0755 -o root -g root "$tmp" "$G2_BIN"
    rm -f "$tmp"
fi
ok "$("$G2_BIN" -version 2>/dev/null | head -1 || echo go2rtc instalado)"

G2_CONF="$APP_DIR/media/go2rtc.yaml"
if [[ ! -f "$G2_CONF" ]]; then
    LAN_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
    sed "s/__LAN_IP__/${LAN_IP:-127.0.0.1}/" "$SRC_DIR/deploy/go2rtc/go2rtc.yaml" > "$G2_CONF"
    ok "go2rtc.yaml criado (candidato WebRTC: ${LAN_IP:-127.0.0.1}:8555)"
else
    ok "go2rtc.yaml existente preservado"
fi
chown "$APP_USER:$APP_USER" "$G2_CONF"
chmod 0600 "$G2_CONF"

# ---------------------------------------------------------------------
# 7. Certificado TLS (autoassinado se não houver um)
# ---------------------------------------------------------------------
SSL_CERT="$SSL_DIR/webcftv.crt"
SSL_KEY="$SSL_DIR/webcftv.key"
if [[ -f /etc/letsencrypt/live/$DOMAIN/fullchain.pem ]]; then
    SSL_CERT=/etc/letsencrypt/live/$DOMAIN/fullchain.pem
    SSL_KEY=/etc/letsencrypt/live/$DOMAIN/privkey.pem
    ok "Usando certificado Let's Encrypt de $DOMAIN"
elif [[ ! -f "$SSL_CERT" ]]; then
    log "Gerando certificado autoassinado para $DOMAIN…"
    LAN_IP="${LAN_IP:-$(hostname -I | awk '{print $1}')}"
    openssl req -x509 -nodes -newkey rsa:3072 -days 825 \
        -keyout "$SSL_KEY" -out "$SSL_CERT" -subj "/CN=$DOMAIN/O=WebCFTV" \
        -addext "subjectAltName=DNS:$DOMAIN,DNS:localhost${LAN_IP:+,IP:$LAN_IP},IP:127.0.0.1" 2>/dev/null
    chmod 0600 "$SSL_KEY"
    warn "Certificado autoassinado: substitua por um válido (ver README, seção HTTPS)"
fi

# ---------------------------------------------------------------------
# 8. Apache2
# ---------------------------------------------------------------------
log "Configurando Apache2…"
a2enmod -q proxy proxy_http proxy_wstunnel rewrite ssl headers http2 >/dev/null
# modelo do site e padrão autoassinado usados pelo auxiliar webcftv-tls (Domínio & HTTPS)
install -m 0644 -o root -g root "$SRC_DIR/deploy/apache/webcftv.conf" "$ETC_DIR/apache-site.conf.tpl"
printf '{"domain": "%s", "cert": "%s", "key": "%s"}\n' "$DOMAIN" "$SSL_CERT" "$SSL_KEY" > "$ETC_DIR/tls-default.json"
chmod 0644 "$ETC_DIR/tls-default.json"
install -m 0755 -o root -g root "$SRC_DIR/deploy/bin/webcftv-tls" /usr/local/sbin/webcftv-tls
TLS_DIR="$ETC_DIR/tls"
if [[ -f "$TLS_DIR/state.json" && -f "$TLS_DIR/fullchain.pem" && -f "$TLS_DIR/privkey.pem" ]]; then
    # certificado enviado pela interface: preserva domínio e arquivos
    TLS_DOMAIN="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["domain"])' "$TLS_DIR/state.json")"
    sed -e "s|__DOMAIN__|$TLS_DOMAIN|g" -e "s|__SSL_CERT__|$TLS_DIR/fullchain.pem|g" \
        -e "s|__SSL_KEY__|$TLS_DIR/privkey.pem|g" -e "s|__REDIRECT_HOST__|$TLS_DOMAIN|g" \
        "$SRC_DIR/deploy/apache/webcftv.conf" > /etc/apache2/sites-available/webcftv.conf
    ok "Certificado de $TLS_DOMAIN (Domínio & HTTPS) preservado"
else
    sed -e "s|__DOMAIN__|$DOMAIN|g" -e "s|__SSL_CERT__|$SSL_CERT|g" -e "s|__SSL_KEY__|$SSL_KEY|g" \
        -e "s|__REDIRECT_HOST__|%{HTTP_HOST}|g" \
        "$SRC_DIR/deploy/apache/webcftv.conf" > /etc/apache2/sites-available/webcftv.conf
fi
a2ensite -q webcftv >/dev/null
if [[ -L /etc/apache2/sites-enabled/000-default.conf ]]; then
    a2dissite -q 000-default >/dev/null
    ok "Site padrão do Apache desabilitado"
fi
apache2ctl configtest 2>&1 | grep -v "Syntax OK" || true
apache2ctl -t >/dev/null 2>&1 || die "configuração do Apache inválida (apache2ctl -t)"
systemctl enable apache2 >/dev/null
systemctl reload-or-restart apache2
ok "Site webcftv habilitado"

# Reinstalação com o mesmo banco: reaplica o certificado salvo em Domínio & HTTPS
if [[ ! -f "$TLS_DIR/state.json" ]]; then
    restored="$(run_app app.cli tls-export --spool /var/lib/webcftv/tls 2>/dev/null || true)"
    if [[ -n "$restored" ]]; then
        if /usr/local/sbin/webcftv-tls process >/dev/null 2>&1; then
            ok "Certificado de $restored restaurado do banco"
        else
            warn "Não foi possível restaurar o certificado de $restored (reaplique em Administração → Domínio & HTTPS)"
        fi
        rm -f /var/lib/webcftv/tls/result-restore-install.json
    fi
fi

# ---------------------------------------------------------------------
# 9. Serviços systemd
# ---------------------------------------------------------------------
log "Instalando serviços systemd…"
for unit in webcftv-go2rtc webcftv-api webcftv-worker webcftv-tls; do
    install -m 0644 "$SRC_DIR/deploy/systemd/$unit.service" "/etc/systemd/system/$unit.service"
done
install -m 0644 "$SRC_DIR/deploy/systemd/webcftv-tls.path" /etc/systemd/system/webcftv-tls.path
systemctl daemon-reload
systemctl enable --now webcftv-tls.path >/dev/null 2>&1 || warn "webcftv-tls.path não iniciou"
for unit in webcftv-go2rtc webcftv-api webcftv-worker; do
    systemctl enable "$unit" >/dev/null 2>&1
    systemctl restart "$unit"
done
sleep 3
for unit in webcftv-go2rtc webcftv-api webcftv-worker; do
    systemctl is-active --quiet "$unit" && ok "$unit ativo" || warn "$unit não iniciou: journalctl -u $unit -n 50"
done

# ---------------------------------------------------------------------
# 10. Firewall (somente se o UFW estiver ativo)
# ---------------------------------------------------------------------
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
    ufw allow 8555/tcp >/dev/null; ufw allow 8555/udp >/dev/null
    ok "UFW: liberadas 80, 443 e 8555 (TCP/UDP)"
fi

# ---------------------------------------------------------------------
# 11. Verificação
# ---------------------------------------------------------------------
health="$(curl -sk --max-time 5 "https://127.0.0.1/api/health" -H "Host: $DOMAIN" || true)"
echo
echo "${c_ok}WebCFTV instalado.${c_off}"
echo "  URL:        https://$DOMAIN/"
echo "  Health:     ${health:-sem resposta (verifique: journalctl -u webcftv-api)}"
[[ -n "$ADMIN_NOTE" ]] && echo "  $ADMIN_NOTE"
echo "  Segredos:   $ENV_FILE (faça backup!)"
echo "  WebRTC:     libere UDP/TCP 8555 no firewall; para acesso externo, ajuste 'candidates' em $G2_CONF"

# limpa o diretório temporário do bootstrap (o código já foi copiado para /opt e /var/www)
if [[ -n "${WEBCFTV_BOOTSTRAP_DIR:-}" && "$SRC_DIR" == "$WEBCFTV_BOOTSTRAP_DIR" && "$SRC_DIR" == /tmp/webcftv-install.* ]]; then
    rm -rf "$WEBCFTV_BOOTSTRAP_DIR"
fi
}

main "$@"
