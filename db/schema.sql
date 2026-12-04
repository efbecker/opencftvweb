-- =====================================================================
-- WebCFTV - Schema PostgreSQL
-- Idempotente: pode ser executado várias vezes sem destruir dados.
-- =====================================================================

-- gen_random_uuid() é nativo no PostgreSQL 13+ (Debian 13 traz o PostgreSQL 17).

-- ---------------------------------------------------------------------
-- Tipos enumerados
-- ---------------------------------------------------------------------
DO $$ BEGIN
    CREATE TYPE user_role AS ENUM ('admin', 'operator', 'viewer');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE connection_mode AS ENUM ('internal', 'external');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE media_transport AS ENUM ('tcp', 'udp', 'multicast');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE server_status AS ENUM ('unknown', 'online', 'offline', 'high_latency');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- 'degraded': host responde, mas a porta RTSP não fala RTSP (porta errada / serviço RTSP desligado)
ALTER TYPE server_status ADD VALUE IF NOT EXISTS 'degraded';

DO $$ BEGIN
    CREATE TYPE export_status AS ENUM ('pending', 'running', 'done', 'failed', 'expired');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- ---------------------------------------------------------------------
-- Usuários e sessões
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id              SERIAL PRIMARY KEY,
    username        VARCHAR(64)  NOT NULL UNIQUE,
    full_name       VARCHAR(128) NOT NULL DEFAULT '',
    password_hash   TEXT         NOT NULL,              -- Argon2id
    role            user_role    NOT NULL DEFAULT 'viewer',
    is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
    must_change_pw  BOOLEAN      NOT NULL DEFAULT FALSE,
    preferences     JSONB        NOT NULL DEFAULT '{}'::jsonb,
    last_login_at   TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Sessões ativas (o JWT carrega o id da sessão; logout/revogação apaga a linha)
CREATE TABLE IF NOT EXISTS sessions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     INTEGER     NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ip          INET,
    user_agent  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

-- Tentativas de login (proteção contra força bruta)
CREATE TABLE IF NOT EXISTS login_attempts (
    id          BIGSERIAL PRIMARY KEY,
    username    VARCHAR(64),
    ip          INET,
    success     BOOLEAN     NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_lookup ON login_attempts(username, created_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts_ip ON login_attempts(ip, created_at);

-- ---------------------------------------------------------------------
-- Servidores CFTV (NVR / DVR / VMS)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS servers (
    id                  SERIAL PRIMARY KEY,
    name                VARCHAR(64)  NOT NULL UNIQUE,        -- ex.: CFTV03
    host                VARCHAR(255) NOT NULL,               -- IP ou hostname
    api_port            INTEGER      NOT NULL DEFAULT 80  CHECK (api_port BETWEEN 1 AND 65535),
    rtsp_port           INTEGER      NOT NULL DEFAULT 554 CHECK (rtsp_port BETWEEN 1 AND 65535),
    onvif_port          INTEGER               DEFAULT NULL CHECK (onvif_port BETWEEN 1 AND 65535),
    description         TEXT         NOT NULL DEFAULT '',
    location            VARCHAR(255) NOT NULL DEFAULT '',
    vendor              VARCHAR(32)  NOT NULL DEFAULT 'generic', -- generic | hikvision | dahua
    timezone            VARCHAR(64)  NOT NULL DEFAULT 'America/Sao_Paulo', -- fuso do relógio do NVR (playback)
    username_enc        TEXT,                                -- Fernet (AES-128-CBC + HMAC-SHA256)
    password_enc        TEXT,                                -- Fernet
    connection_mode     connection_mode NOT NULL DEFAULT 'internal',
    transport           media_transport NOT NULL DEFAULT 'tcp',
    auto_login          BOOLEAN      NOT NULL DEFAULT TRUE,  -- conecta ao abrir a interface
    auto_connect        BOOLEAN      NOT NULL DEFAULT TRUE,  -- reconecta automaticamente se cair
    enabled             BOOLEAN      NOT NULL DEFAULT TRUE,
    status              server_status NOT NULL DEFAULT 'unknown',
    latency_ms          INTEGER,
    last_check_at       TIMESTAMPTZ,
    last_status_change  TIMESTAMPTZ,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Histórico de mudanças de status (para relatórios de disponibilidade)
CREATE TABLE IF NOT EXISTS server_status_log (
    id          BIGSERIAL PRIMARY KEY,
    server_id   INTEGER       NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
    status      server_status NOT NULL,
    latency_ms  INTEGER,
    detail      TEXT,
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_server_status_log ON server_status_log(server_id, created_at DESC);

-- ---------------------------------------------------------------------
-- Grupos de câmeras e câmeras
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS camera_groups (
    id          SERIAL PRIMARY KEY,
    name        VARCHAR(128) NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cameras (
    id              SERIAL PRIMARY KEY,
    server_id       INTEGER      NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
    group_id        INTEGER      REFERENCES camera_groups(id) ON DELETE SET NULL,
    channel         INTEGER      NOT NULL DEFAULT 1,
    name            VARCHAR(128) NOT NULL,
    -- Caminho RTSP (ex.: /Streaming/Channels/101) ou URL completa. Vazio = padrão do fabricante.
    main_path       TEXT         NOT NULL DEFAULT '',
    sub_path        TEXT         NOT NULL DEFAULT '',
    has_ptz         BOOLEAN      NOT NULL DEFAULT FALSE,
    has_audio       BOOLEAN      NOT NULL DEFAULT FALSE,
    onvif_host      VARCHAR(255),          -- quando o PTZ é na câmera e não no NVR
    onvif_port      INTEGER,
    onvif_profile   VARCHAR(128),          -- ProfileToken ONVIF (descoberto se vazio)
    sort_order      INTEGER      NOT NULL DEFAULT 0,
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (server_id, channel)
);
CREATE INDEX IF NOT EXISTS idx_cameras_server ON cameras(server_id);
CREATE INDEX IF NOT EXISTS idx_cameras_group ON cameras(group_id);

-- ---------------------------------------------------------------------
-- RBAC: restrição de acesso por servidor e por grupo de câmeras
-- (Administradores acessam tudo; demais papéis só o que estiver aqui)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS user_server_access (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    server_id   INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, server_id)
);

CREATE TABLE IF NOT EXISTS user_group_access (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES camera_groups(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, group_id)
);

-- ---------------------------------------------------------------------
-- Layouts de Matriz Virtual (por operador)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS layouts (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER      NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        VARCHAR(128) NOT NULL,
    grid        VARCHAR(8)   NOT NULL DEFAULT '2x2',   -- 1x1, 2x2, 3x3, 4x4, 1+5, 1+7
    cells       JSONB        NOT NULL DEFAULT '[]'::jsonb, -- [camera_id|null, ...]
    rotation_s  INTEGER      NOT NULL DEFAULT 0,       -- 0 = sem rotação
    is_default  BOOLEAN      NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (user_id, name)
);

-- ---------------------------------------------------------------------
-- Links de quiosque (modo NOC sem senha, somente visualização)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS kiosk_links (
    id             SERIAL PRIMARY KEY,
    name           VARCHAR(128) NOT NULL,
    token_hash     CHAR(64)     NOT NULL UNIQUE,         -- SHA-256 do token (busca)
    token_enc      TEXT         NOT NULL,                -- token cifrado (Fernet) p/ copiar o link de novo
    layout_ids     INTEGER[]    NOT NULL,                -- 1 layout ou vários em rotação
    rotation_s     INTEGER      NOT NULL DEFAULT 0,      -- 0 = sem rotação
    fit            VARCHAR(8)   NOT NULL DEFAULT 'cover', -- cover (preencher) | contain (ajustar)
    allowed_cidrs  TEXT[]       NOT NULL DEFAULT '{}',   -- vazio = qualquer IP
    expires_at     TIMESTAMPTZ,
    revoked_at     TIMESTAMPTZ,
    created_by     INTEGER      REFERENCES users(id) ON DELETE SET NULL,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_used_at   TIMESTAMPTZ,
    last_ip        INET
);

-- ---------------------------------------------------------------------
-- Domínio & HTTPS (linha única). A chave privada fica cifrada (Fernet).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tls_settings (
    id             SMALLINT     PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    domain         VARCHAR(253) NOT NULL,
    fullchain_pem  TEXT         NOT NULL,
    key_enc        TEXT         NOT NULL,
    chain_count    INTEGER      NOT NULL,
    issuer         TEXT         NOT NULL,
    subject        TEXT         NOT NULL,
    names          TEXT[]       NOT NULL,
    not_before     TIMESTAMPTZ  NOT NULL,
    not_after      TIMESTAMPTZ  NOT NULL,
    sha256         VARCHAR(95)  NOT NULL,
    uploaded_by    VARCHAR(64),
    uploaded_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    active         BOOLEAN      NOT NULL DEFAULT TRUE,
    last_apply_ok  BOOLEAN,
    last_apply_msg TEXT,
    last_apply_at  TIMESTAMPTZ
);

-- ---------------------------------------------------------------------
-- Active Directory / LDAP (linha única) e mapeamento grupo -> perfil
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ldap_settings (
    id            SMALLINT     PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled       BOOLEAN      NOT NULL DEFAULT FALSE,
    servers       TEXT         NOT NULL DEFAULT '',      -- um por linha, em ordem de preferência
    starttls      BOOLEAN      NOT NULL DEFAULT FALSE,
    verify_cert   BOOLEAN      NOT NULL DEFAULT TRUE,
    ca_pem        TEXT         NOT NULL DEFAULT '',
    bind_dn       TEXT         NOT NULL DEFAULT '',
    bind_pw_enc   TEXT,                                  -- Fernet
    user_base     TEXT         NOT NULL DEFAULT '',
    user_filter   TEXT         NOT NULL DEFAULT '(&(objectClass=user)(sAMAccountName={username}))',
    group_base    TEXT         NOT NULL DEFAULT '',
    nested        BOOLEAN      NOT NULL DEFAULT TRUE,
    timeout_s     INTEGER      NOT NULL DEFAULT 5,
    default_role  VARCHAR(16)  NOT NULL DEFAULT 'deny',  -- deny | viewer | operator | admin
    updated_by    VARCHAR(64),
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ldap_group_maps (
    id          SERIAL PRIMARY KEY,
    group_dn    TEXT        NOT NULL,
    role        user_role   NOT NULL,
    server_ids  INTEGER[]   NOT NULL DEFAULT '{}',   -- escopo (operador/visualizador)
    group_ids   INTEGER[]   NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ldap_group_maps_dn ON ldap_group_maps (lower(group_dn));

-- origem do usuário: local (senha Argon2) ou ldap (provisionado no login pelo AD)
ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_source VARCHAR(8) NOT NULL DEFAULT 'local';
ALTER TABLE users ADD COLUMN IF NOT EXISTS ldap_dn TEXT;
-- usuário do AD: TRUE = perfil/escopo vêm dos grupos a cada login; FALSE = perfil fixo (pré-cadastro)
ALTER TABLE users ADD COLUMN IF NOT EXISTS role_from_groups BOOLEAN NOT NULL DEFAULT TRUE;

-- ---------------------------------------------------------------------
-- Sessões de playback (streams temporários no go2rtc)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS playback_sessions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     INTEGER     NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id   INTEGER     NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    starts_at   TIMESTAMPTZ NOT NULL,
    ends_at     TIMESTAMPTZ NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_playback_expires ON playback_sessions(expires_at);

-- ---------------------------------------------------------------------
-- Exportações de vídeo (.mp4)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS exports (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     INTEGER       NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id   INTEGER       REFERENCES cameras(id) ON DELETE SET NULL,
    starts_at   TIMESTAMPTZ   NOT NULL,
    ends_at     TIMESTAMPTZ   NOT NULL,
    status      export_status NOT NULL DEFAULT 'pending',
    file_path   TEXT,
    file_size   BIGINT,
    error       TEXT,
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    CHECK (ends_at > starts_at)
);
CREATE INDEX IF NOT EXISTS idx_exports_status ON exports(status, created_at);

-- ---------------------------------------------------------------------
-- Auditoria
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGSERIAL PRIMARY KEY,
    user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    username    VARCHAR(64),
    action      VARCHAR(64)  NOT NULL,     -- login, login_failed, server.create, ptz.move, export.create...
    target_type VARCHAR(32),
    target_id   VARCHAR(64),
    detail      JSONB        NOT NULL DEFAULT '{}'::jsonb,
    ip          INET,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action, created_at DESC);

-- ---------------------------------------------------------------------
-- Gatilho genérico de updated_at
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION touch_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$ LANGUAGE plpgsql;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['users', 'servers', 'cameras', 'layouts'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS trg_%1$s_updated ON %1$s', t);
        EXECUTE format('CREATE TRIGGER trg_%1$s_updated BEFORE UPDATE ON %1$s
                        FOR EACH ROW EXECUTE FUNCTION touch_updated_at()', t);
    END LOOP;
END $$;
