# WebCFTV

Sistema web **100% open-source** para monitoramento de câmeras (CFTV/VMS), feito para substituir clientes desktop
legados no Windows. Roda direto no navegador (Chrome, Firefox, Edge e Safari), sem plugins, e é hospedado em
**Debian 13 (Trixie) ou posterior** com **Apache2**.

| Camada | Tecnologia |
|---|---|
| Servidor web / reverse proxy | Apache2 (`mod_proxy`, `mod_proxy_http`, `mod_proxy_wstunnel`, `mod_rewrite`, `mod_ssl`, `mod_headers`) |
| Backend / API | Python 3 + FastAPI + Uvicorn, gerenciado por `systemd` |
| Banco de dados | PostgreSQL (criado automaticamente pelo `install.sh`) |
| Media gateway | [go2rtc](https://github.com/AlexxIT/go2rtc) (binário único): RTSP/ONVIF para WebRTC, com fallback MSE e HLS |
| Frontend | HTML5, CSS3 (tema escuro NOC) e JavaScript ES6+ puro, sem frameworks |

---

## 1. Arquitetura e fluxo de dados

```
┌──────────────────────────────── Navegador (Chrome / Firefox / Edge / Safari) ───────────────────────────────┐
│  login.html · index.html · js/*.js (ES modules)                                                              │
│  ┌──────────────┐  ┌──────────────────────┐  ┌────────────────────────────┐  ┌───────────────────────────┐  │
│  │ REST (fetch) │  │ WS de vídeo (wss://) │  │ Mídia WebRTC (SRTP/DTLS)   │  │ HLS (fallback Safari/iOS)  │  │
│  └──────┬───────┘  └──────────┬───────────┘  └─────────────┬──────────────┘  └─────────────┬─────────────┘  │
└─────────┼─────────────────────┼────────────────────────────┼───────────────────────────────┼────────────────┘
          │ HTTPS :443          │ WSS :443                   │ UDP/TCP :8555 (direto)        │ HTTPS :443
          ▼                     ▼                            │                               ▼
┌───────────────────────── Apache2 (TLS, HSTS, CSP, estáticos) ─────────────────────────────────────────────┐
│  /            -> /var/www/webcftv (frontend)                                                               │
│  /api/stream/ws -> ws://127.0.0.1:8000  (mod_proxy_wstunnel)                                              │
│  /api/*       -> http://127.0.0.1:8000  (mod_proxy_http)                                                  │
└──────────┬─────────────────────┬──────────────────────────────────────────────────────────────────────────┘
           ▼                     ▼                            │
┌──────────────────── webcftv-api (FastAPI/Uvicorn, 127.0.0.1:8000) ───────────────┐
│ • Login (Argon2id) · sessão JWT em cookie HttpOnly/Secure/SameSite=Strict         │
│ • RBAC (Administrador / Operador NOC / Visualizador) por servidor e grupo        │
│ • CRUD de servidores (credenciais Fernet) · câmeras · grupos · layouts           │
│ • Relay WS autenticado → go2rtc  (valida sessão + permissão da câmera)           │      ┌──────────────┐
│ • PTZ: API HTTP do fabricante (ISAPI / CGI) ou ONVIF (SOAP)  ─────────────────────┼─────▶│              │
│ • Busca de gravações e playback (ISAPI / mediaFileFind) ──────────────────────────┼─────▶│  Servidores  │
│ • Auditoria de logins, alterações, PTZ, snapshots e exportações                  │      │  CFTV / NVR  │
└──────────┬──────────────────────────────┬─────────────────────────────────────────┘      │  DVR / VMS   │
           │ SQL                          │ HTTP 127.0.0.1:1984 (API) / WS                 │  Câmeras IP  │
           ▼                              ▼                                                │              │
┌──────────────────┐   ┌──────────────── webcftv-go2rtc ─────────────────┐  RTSP :554     │              │
│   PostgreSQL     │   │ streams camN_main / camN_sub / pb_<sessão>      │◀───────────────│              │
│ users, servers,  │   │ RTSP (TCP nativo · UDP/multicast via FFmpeg)    │  (TCP/UDP/     │              │
│ cameras, layouts,│   │ → WebRTC :8555 · MSE (fMP4 via WS) · HLS        │   multicast)   └──────────────┘
│ audit_log, ...   │   └─────────────────────────────────────────────────┘                        ▲
└────────▲─────────┘                                                                              │
         │            ┌───────────── webcftv-worker ─────────────┐   TCP + RTSP OPTIONS           │
         └────────────│ healthcheck contínuo (Online/Offline/     │────────────────────────────────┘
                      │ Latência Alta) · sync go2rtc · exportação │   RTSP de playback (FFmpeg → .mp4)
                      │ MP4 (FFmpeg) · limpeza                    │
                      └───────────────────────────────────────────┘
```

**Ao vivo, passo a passo**

1. O operador arrasta uma câmera para uma célula. O frontend abre `wss://host/api/stream/ws?camera=12&quality=sub`.
2. O Apache encaminha o WebSocket para a API. A API valida o cookie de sessão, o `Origin` (contra Cross-Site
   WebSocket Hijacking) e se o usuário pode ver a câmera 12.
3. A API garante que o stream `cam12_sub` existe no go2rtc, montando a URL RTSP com as credenciais descriptografadas, e
   repassa as mensagens para `ws://127.0.0.1:1984/api/ws?src=cam12_sub`.
4. O navegador envia uma oferta **WebRTC**. Se a conexão ICE fecha em até 5 s, o vídeo flui direto do go2rtc pela porta
   **8555**, com latência abaixo de 500 ms. Se não fecha (firewall, NAT, navegador), o player cai para **MSE** (fMP4 pelo
   mesmo WebSocket) e, por último, **HLS** (Safari/iOS antigos).
5. O go2rtc só conecta no NVR enquanto há alguém assistindo e compartilha uma única conexão RTSP entre todos os operadores
   que veem a mesma câmera.

O go2rtc escuta apenas em `127.0.0.1:1984`. Nenhum navegador fala com ele sem passar pela API autenticada. A única porta
exposta além de 80/443 é a 8555 (mídia WebRTC, criptografada com DTLS-SRTP).

---

## 2. Estrutura de diretórios

**Repositório**

```
.
├── install.sh                      # instalador idempotente (Debian 13+)
├── db/schema.sql                   # schema PostgreSQL (idempotente)
├── backend/
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py                 # app FastAPI
│   │   ├── worker.py               # healthcheck, sync go2rtc, exportações, limpeza
│   │   ├── cli.py                  # init-db, create-admin, gen-keys, rotate-fernet
│   │   ├── config.py · db.py · security.py · acl.py · audit.py · health.py
│   │   ├── go2rtc.py               # cliente da API do go2rtc + montagem das fontes
│   │   ├── onvif.py · ptz.py       # PTZ (ONVIF SOAP + APIs HTTP dos fabricantes)
│   │   ├── drivers/                # generic · hikvision (ISAPI) · dahua/intelbras (CGI)
│   │   └── routers/                # auth, users, servers, cameras, layouts, stream, ptz, playback, system
│   └── tests/                      # pytest (unitários + integração com PostgreSQL)
├── frontend/                       # publicado em /var/www/webcftv
│   ├── index.html · login.html
│   ├── css/app.css
│   └── js/ app.js · api.js · ui.js · player.js · live.js · ptz.js · playback.js · admin.js · login.js
└── deploy/
    ├── apache/webcftv.conf         # VirtualHost (HTTP→HTTPS, TLS, proxy REST + WebSocket)
    ├── systemd/webcftv-{api,worker,go2rtc}.service
    └── go2rtc/go2rtc.yaml          # modelo de configuração do media gateway
```

**No servidor (após o `install.sh`)**

```
/opt/webcftv/
├── backend/          # código Python (root:root, somente leitura para o serviço)
├── venv/             # ambiente virtual Python
├── db/schema.sql
├── media/            # go2rtc (binário) + go2rtc.yaml (0600, webcftv)
└── exports/          # arquivos .mp4 exportados (expiram após 24 h)
/var/www/webcftv/     # frontend estático servido pelo Apache
/etc/webcftv/
├── webcftv.env       # segredos: JWT, chave Fernet, senha do banco (0640 root:webcftv)
└── ssl/              # certificado autoassinado, se não houver Let's Encrypt
/etc/apache2/sites-available/webcftv.conf
/etc/systemd/system/webcftv-{api,worker,go2rtc}.service
```

---

## 3. Instalação

### Instalação rápida com curl (recomendada)

Em um Debian 13 (Trixie) ou posterior, 64 bits:

```bash
curl -fsSL https://raw.githubusercontent.com/efbecker/opencftvweb/main/install.sh | sudo bash
```

As opções são passadas como variáveis de ambiente **depois do `sudo`**:

```bash
curl -fsSL https://raw.githubusercontent.com/efbecker/opencftvweb/main/install.sh | \
    sudo WEBCFTV_DOMAIN=cftv.suaempresa.local GO2RTC_VERSION=1.9.13 bash
```

| Variável | Padrão | Descrição |
|---|---|---|
| `WEBCFTV_DOMAIN` | `hostname -f` | Nome do site (VirtualHost e certificado) |
| `WEBCFTV_ADMIN_USER` | `admin` | Login do administrador inicial |
| `WEBCFTV_API_WORKERS` | `2` | Processos do Uvicorn |
| `GO2RTC_VERSION` | `latest` | Versão do go2rtc (ex.: `1.9.13`) |
| `WEBCFTV_REF` | `main` | Branch ou tag do repositório a instalar (ex.: `v1.0.0`) |
| `WEBCFTV_REPO` | `efbecker/opencftvweb` | Repositório de origem (para forks) |
| `SKIP_OS_CHECK` | `0` | `1` ignora a verificação de versão do Debian |

Executado via pipe, o script baixa o código do GitHub (`codeload.github.com`, tarball de `WEBCFTV_REF`) para um
diretório temporário, se reexecuta a partir dele e apaga o temporário no fim. Todo o script fica dentro de uma função
chamada só na última linha, então um download interrompido não executa nada pela metade. Para **atualizar**, rode o mesmo
comando de novo.

> Prefere revisar antes de executar? `curl -fsSLO https://raw.githubusercontent.com/efbecker/opencftvweb/main/install.sh`,
> leia o arquivo e rode `sudo bash install.sh`.

### Instalação a partir de um clone

```bash
git clone https://github.com/efbecker/opencftvweb.git
cd opencftvweb
sudo WEBCFTV_DOMAIN=cftv.suaempresa.local ./install.sh
```

### O que o script faz

1. confere a versão do Debian e a arquitetura (amd64/arm64);
2. instala via `apt`: apache2, postgresql, python3-venv, ffmpeg e utilitários;
3. cria o usuário de sistema `webcftv` e os diretórios `/opt/webcftv` e `/var/www/webcftv`;
4. copia o código, cria o venv e instala as dependências Python;
5. gera **uma única vez** os segredos (JWT, chave Fernet, senha do banco) em `/etc/webcftv/webcftv.env`;
6. cria o role e o banco no PostgreSQL e aplica o `schema.sql`;
7. cria o administrador inicial com senha temporária (exibida no fim e salva em `/root/webcftv-admin.txt`; a troca é
   obrigatória no primeiro acesso);
8. baixa o binário do go2rtc (`GO2RTC_VERSION=1.9.13` fixa uma versão; o padrão é a última) e gera o `go2rtc.yaml` com o IP
   da LAN como candidato WebRTC;
9. gera um certificado autoassinado, ou usa o do Let's Encrypt se já existir;
10. habilita os módulos e o site no Apache e desabilita o site padrão;
11. instala, habilita e reinicia os serviços `systemd`;
12. libera 80, 443 e 8555 (TCP/UDP) no UFW, se ele estiver ativo.

Rodar de novo (via curl ou clone) **atualiza** código, dependências e configuração do Apache e do systemd. Segredos, banco, `go2rtc.yaml` e
certificados são preservados.

### HTTPS com certificado válido

**Pela interface (recomendado):** Administração → **Domínio & HTTPS**. Informe o domínio, envie o certificado
(PEM/CRT, pode ser fullchain), a chave privada sem senha e, se precisar, a cadeia intermediária. O WebCFTV valida
(chave × certificado, domínio coberto pelo SAN/curinga, validade), grava no banco (chave cifrada), ajusta o
`ServerName`, redireciona HTTP → `https://domínio` e recarrega o Apache após `apache2ctl configtest`
(desfaz tudo se o teste falhar). Numa reinstalação com o mesmo banco, o certificado volta sozinho.

Segurança: a API continua sem privilégios (sem sudo, `NoNewPrivileges`). Ela só deixa um pedido em
`/var/lib/webcftv/tls/`; o `webcftv-tls.path` aciona o auxiliar `/usr/local/sbin/webcftv-tls` (root), que revalida
tudo e grava apenas em `/etc/webcftv/tls/` e no site do Apache. Toda troca fica na auditoria (`tls.*`).

**Por linha de comando (Let's Encrypt):**

```bash
apt install certbot python3-certbot-apache
certbot certonly --webroot -w /var/www/webcftv -d cftv.suaempresa.com.br
WEBCFTV_DOMAIN=cftv.suaempresa.com.br ./install.sh   # passa a usar o certificado do Let's Encrypt
```

### WebRTC fora da LAN (WAN/NAT)

Libere **UDP e TCP 8555** até o servidor e informe o IP público em `/opt/webcftv/media/go2rtc.yaml`:

```yaml
webrtc:
  candidates:
    - 192.168.10.20:8555
    - 203.0.113.10:8555   # IP público
```

Depois rode `systemctl restart webcftv-go2rtc`. Se a 8555 estiver bloqueada, o player usa MSE pelo próprio HTTPS
automaticamente, com latência um pouco maior (cerca de 1 a 2 s).

### Operação

```bash
systemctl status webcftv-api webcftv-worker webcftv-go2rtc
journalctl -u webcftv-api -f
curl -k https://localhost/api/health
cd /opt/webcftv/backend && sudo -u webcftv bash -c 'set -a; . /etc/webcftv/webcftv.env; /opt/webcftv/venv/bin/python -m app.cli create-admin --username admin --force'   # redefinir senha
```

**Backup:** `pg_dump webcftv` + `/etc/webcftv/webcftv.env`. Sem a `WEBCFTV_FERNET_KEY`, as senhas dos NVRs gravadas no
banco não podem ser lidas.

---

## 4. Funcionalidades

### A. Servidores CFTV
- CRUD completo: nome, IP/hostname, porta de API, porta RTSP, porta ONVIF, descrição, localidade, fabricante e fuso horário.
- Credenciais criptografadas com **Fernet** (AES-128-CBC + HMAC-SHA256, chave de 256 bits). Elas nunca voltam para o
  navegador. `python -m app.cli rotate-fernet --old-key ...` troca a chave.
- **Método de conexão:** Interna (LAN/VPN) ou Externa (WAN/NAT). A externa força RTSP sobre TCP e usa um limite de latência
  maior no healthcheck.
- **Transporte:** Unicast TCP (cliente RTSP nativo do go2rtc), Unicast UDP (via FFmpeg) ou Multicast
  (`ffmpeg -rtsp_transport udp_multicast`, republicado no go2rtc).
- **Auto-Login:** conecta o servidor na árvore ao abrir a interface; sem ele, aparece o botão "Conectar".
  **Auto-Conectar:** os players reconectam sozinhos quando o stream cai.
- **Healthcheck** a cada 15 s no worker: RTSP `OPTIONS` + TCP na porta de API. Os estados são `Online`, `Offline` e
  `Latência Alta` (padrão: acima de 150 ms na LAN e 400 ms na WAN), com histórico em `server_status_log`.
- **Descoberta automática:**
  - **Procurar na rede** (aba Servidores): varredura ONVIF **WS-Discovery**. Sem faixa, usa multicast e só alcança o mesmo
    segmento de rede. Com uma faixa (ex.: `192.168.10.0/24`, até /22), envia probes unicast para a porta UDP 3702 e
    funciona por roteador ou VPN. Cada equipamento encontrado pode ser adicionado como servidor com um clique.
  - **Descobrir câmeras** (por servidor): lista os canais pela API do fabricante (Hikvision ISAPI, Dahua/Intelbras CGI,
    Digifort `GetCameras`) ou por **ONVIF** (`GetProfiles` + `GetStreamUri`: um canal por fonte de vídeo, 1º perfil = main,
    2º = sub, PTZ detectado) e importa em lote com nomes, URLs RTSP e grupo. Quando a API do fabricante falha, o sistema
    tenta ONVIF. Um servidor recém-cadastrado já abre a descoberta automaticamente.

### B. Ao vivo e Matriz Virtual
- Mosaicos `1x1`, `2x2`, `3x3`, `4x4`, `1+5` e `1+7` (atalhos `Alt+1/2/3/4/5/7`).
- Arrastar e soltar da árvore para qualquer célula, entre células (troca sem reiniciar os streams) e duplo clique na árvore.
- **Dual-stream:** sub-stream em mosaicos e main-stream ao maximizar com duplo clique (`1x1`). Outro duplo clique
  restaura o mosaico.
- **Modo NOC** (botão ou `F11`): esconde menus, entra em tela cheia e mostra relógio. `Esc` sai.
- **Rotação automática** a cada N segundos: entre páginas de câmeras ou entre layouts salvos.
- **Layouts por operador** (nome, grade, câmeras, rotação e layout padrão). O último mosaico também é lembrado
  automaticamente.

### C. PTZ, áudio e snapshot
- Painel PTZ flutuante e arrastável: 8 direções, zoom, foco, velocidade, presets e setas do teclado. Funciona no modo
  "segurar para mover".
- Ordem de tentativa: API HTTP do fabricante (Hikvision ISAPI `PTZCtrl`, Dahua/Intelbras `ptz.cgi`), depois **ONVIF**
  (`ContinuousMove`, `Stop`, `GotoPreset` e `Imaging.Move` para foco, com WS-Security digest).
- Mudo e volume por célula.
- Snapshot em PNG com nome da câmera e data/hora gravados na imagem. Sem quadro no navegador, a API devolve um JPEG do
  main-stream gerado pelo go2rtc.

### D. Playback e exportação
- Busca por servidor, câmera, data e hora.
- Timeline em canvas com gravação contínua (verde), eventos de movimento (laranja) e trecho selecionado (azul).
- Clique na timeline para reproduzir a partir daquele ponto. Velocidades 1x, 2x, 4x e 8x.
- Recorte com os botões Início/Fim ou Shift+clique na timeline. A exportação gera um **.mp4** (FFmpeg, sem
  recodificação) em uma fila no worker; o arquivo fica disponível para download por 24 h.

### E. Segurança, multi-tenant e auditoria
- Senhas com **Argon2id**. Sessão em JWT HS256 dentro de cookie `HttpOnly; Secure; SameSite=Strict`, vinculada à tabela
  `sessions`, o que permite logout e revogação imediata (troca de senha, desativação).
- Proteção contra força bruta: 5 falhas por usuário (15 por IP) bloqueiam por 15 minutos.
- Proteção CSRF: SameSite=Strict + cabeçalho obrigatório `X-WebCFTV` nas mutações.
- WebSocket com verificação de `Origin`. CSP restritiva, HSTS, `X-Frame-Options: DENY` e `nosniff`.
- **RBAC**:

  | Permissão | Administrador | Operador NOC | Visualizador |
  |---|:-:|:-:|:-:|
  | Ao vivo e snapshot | ✓ | ✓ | ✓ |
  | Layouts próprios | ✓ | ✓ | ✓ |
  | Áudio | ✓ | ✓ | |
  | PTZ | ✓ | ✓ | |
  | Playback e exportação | ✓ | ✓ | |
  | Servidores, câmeras, usuários e auditoria | ✓ | | |

  Operadores e visualizadores só enxergam os **servidores** e **grupos de câmeras** liberados para eles.
- **Auditoria** de logins (inclusive falhas e bloqueios), alterações de servidores, câmeras, usuários e grupos, comandos
  PTZ, snapshots, buscas, playback e exportações (criação e download). Há filtro por ação e período e exportação em CSV.
  A retenção padrão é de 365 dias.

---

### Active Directory / LDAP

**Administração → Active Directory**: servidores (um por linha, com failover), LDAPS ou StartTLS com validação
do certificado (CA própria opcional), conta de serviço (senha cifrada), base e filtro de usuário (`{username}`),
grupos aninhados (`LDAP_MATCHING_RULE_IN_CHAIN`) e o perfil para quem não está em grupo mapeado (padrão: negar).

- Mapeamento **grupo DN → perfil** (Administrador, Operador NOC, Visualizador). Vale o perfil mais alto, e o escopo
  (servidores e grupos de câmeras) é a soma dos grupos do usuário.
- No primeiro login, o usuário do AD é criado no WebCFTV. Perfil, nome e escopo são recalculados a cada login, e
  desativar o usuário no WebCFTV bloqueia o acesso mesmo com a senha certa no AD.
- Usuários locais (como o `admin`) continuam entrando com a senha local, inclusive com o AD fora do ar.
- Botões **Testar conexão**, **Buscar grupos** (sem a senha do usuário, com botão para mapear) e **Testar login**.
  Logins, recusas e alterações ficam na auditoria (`login`, `login_failed`, `ldap.*`).

### Links NOC (quiosque sem senha)

Para telas de parede e gerenciadores de vídeo-wall: **Administração → Links NOC → + Novo link**.

- Escolha um ou mais layouts salvos (com vários, a tela alterna entre eles no intervalo definido).
- Opcional: IPs/faixas permitidos (ex.: `10.20.0.0/24`) e data de expiração.
- O endereço gerado (`https://servidor/kiosk.html#<token>`) abre direto em modo NOC, **somente visualização**
  (sem PTZ, playback, snapshot, áudio ou administração). Pode ser usado em iframe.
- O token (256 bits) fica no fragmento `#` e não aparece nos logs do Apache. "Copiar link" mostra o endereço de novo.
- Editar o layout atualiza as telas em até 1 minuto; **Revogar** derruba o acesso no mesmo intervalo.
- Acessos, recusas, criação, cópia e revogação ficam na auditoria (`kiosk.*`).

## 5. Compatibilidade de fabricantes e limitações conhecidas

| Recurso | Genérico (RTSP/ONVIF) | Hikvision (ISAPI) | Dahua / Intelbras (CGI) | Digifort |
|---|---|---|---|---|
| Ao vivo (main/sub) | ✓ (URLs via ONVIF ou informadas) | ✓ (`/Streaming/Channels/N01` e `N02`) | ✓ (`/cam/realmonitor`) | ✓ (Servidor RTSP do Digifort) |
| Descoberta de canais | ✓ ONVIF | ✓ ISAPI, com fallback ONVIF | ✓ CGI, com fallback ONVIF | ✓ API HTTP (`GetCameras`) |
| PTZ | ✓ ONVIF | ✓ ISAPI, com fallback ONVIF | ✓ `ptz.cgi`, com fallback ONVIF | ONVIF direto na câmera |
| Busca de gravações e eventos | ✗ | ✓ | ✓ | ✗ (a fazer) |
| Playback e exportação MP4 | ✗ | ✓ | ✓ | ✗ (a fazer) |

**Digifort:** a porta **8600** é a do protocolo proprietário cliente/servidor do Digifort e **não** é usada pelo WebCFTV.
Cadastre o servidor com fabricante *Digifort*, **porta de API = 8601** (API HTTP do Digifort) e **porta RTSP** igual à
configurada em *Administração → Servidor RTSP* no Digifort, que precisa estar habilitado. O vídeo é lido de
`rtsp://servidor:porta/Interface/Cameras/Media?Camera=NOME`. Para PTZ, informe o host ONVIF da própria câmera no cadastro
dela.

O que é preciso saber, sem rodeios:

- **Playback depende da API de cada fabricante.** Estão implementados Hikvision (ISAPI `ContentMgmt/search` +
  `/Streaming/tracks`) e Dahua/Intelbras (`mediaFileFind.cgi` + `/cam/playback`), escritos a partir da documentação pública
  desses protocolos. **Ainda não foram validados contra equipamentos reais neste projeto.** Firmwares variam, então teste
  com o seu NVR. Para outros VMS (por exemplo Milestone, ou o playback do Digifort) é preciso
  escrever um driver em `backend/app/drivers/`. O
  driver Digifort já faz ao vivo e descoberta, mas ainda não faz playback. A interface (`search`, `playback_url`, `ptz_*`, `discover`) é pequena e está
  documentada em `drivers/base.py`.
- **Velocidades 2x, 4x e 8x** usam `playbackRate` no navegador. Como o NVR envia a gravação por RTSP em tempo real, acima de
  1x o buffer esvazia e o vídeo passa a alternar entre avançar e esperar. O comando nativo de velocidade do NVR (cabeçalho
  RTSP `Scale`) não é repassado pelo go2rtc.
- **Mapeamento ONVIF em NVRs:** sem `ProfileToken` configurado na câmera, o PTZ via ONVIF escolhe o perfil pela ordem das
  fontes de vídeo (canal N = N-ésima fonte). Isso funciona na maioria dos NVRs, mas não em todos. Quando necessário,
  informe o token ou o host ONVIF da própria câmera no cadastro.
- **No `ptz.cgi` da Dahua o índice do canal começa em 0**, e o driver já faz essa conversão. Alguns modelos antigos usam
  base 1.
- O go2rtc grava os streams criados via API no `go2rtc.yaml` (com credenciais). Por isso o arquivo tem permissão `0600` e
  pertence ao usuário `webcftv`.
- **H.265:** WebRTC e MSE com H.265 só funcionam em navegadores com suporte (Safari, e Chrome/Edge com aceleração por
  hardware). Para Firefox, configure o sub-stream do NVR em H.264.
- O relay de MSE passa pelo Python. Para dezenas de operadores simultâneos em MSE, aumente `WEBCFTV_API_WORKERS`. Com
  WebRTC (o modo padrão), a mídia não passa pela API.

---

## 6. Desenvolvimento e testes

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

# testes unitários (sem dependências externas)
pytest

# + testes de integração (banco DESCARTÁVEL: o schema é recriado)
WEBCFTV_TEST_DATABASE_URL=postgresql://webcftv:webcftv@127.0.0.1:5432/webcftv_test pytest

# rodar localmente servindo o frontend pelo uvicorn (sem Apache)
export WEBCFTV_JWT_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(48))')
export WEBCFTV_FERNET_KEY=$(python -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')
export WEBCFTV_DATABASE_URL=postgresql://webcftv:webcftv@127.0.0.1:5432/webcftv WEBCFTV_COOKIE_SECURE=false
python -m app.cli init-db --schema ../db/schema.sql
python -m app.cli create-admin --username admin --password 'Admin@12345'
WEBCFTV_SERVE_FRONTEND=../frontend uvicorn app.main:app --reload
```

A documentação interativa da API fica em `/api/docs`.

Principais variáveis de ambiente (`/etc/webcftv/webcftv.env`): `WEBCFTV_DATABASE_URL`, `WEBCFTV_JWT_SECRET`,
`WEBCFTV_FERNET_KEY`, `WEBCFTV_GO2RTC_URL`, `WEBCFTV_SESSION_HOURS` (12), `WEBCFTV_REMEMBER_DAYS` (30),
`WEBCFTV_HEALTH_INTERVAL` (15), `WEBCFTV_LATENCY_WARN_LAN` (150), `WEBCFTV_LATENCY_WARN_WAN` (400),
`WEBCFTV_EXPORT_MAX_MIN` (60), `WEBCFTV_EXPORT_RETENTION_H` (24), `WEBCFTV_AUDIT_RETENTION_DAYS` (365),
`WEBCFTV_API_WORKERS` (2).

## Licença

MIT. O go2rtc é distribuído sob licença MIT pelo seu autor e é baixado durante a instalação.
