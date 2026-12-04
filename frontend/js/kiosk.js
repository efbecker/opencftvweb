// Modo quiosque: NOC sem senha, somente visualização, a partir de um link gerado pelo administrador.
// O token fica no fragmento da URL (#...) e é trocado por uma sessão curta; nada é salvo no navegador.

import {GRIDS} from './live.js';
import {CftvPlayer} from './player.js';
import {fill, fmtDateTime, h} from './ui.js';

const root = document.getElementById('kiosk');
const token = decodeURIComponent(location.hash.slice(1));
let session = null;
let config = null;
let configKey = '';
let layoutIndex = 0;
let rotTimer = null;
let tiles = [];

function message(title, text) {
    stopAll();
    fill(root, h('div.kiosk-msg', h('img', {src: '/img/logo.svg', alt: '', width: 48, height: 48}),
        h('h2', title), h('p.muted', text)));
}

async function openSession(renew = false) {
    const r = await fetch('/api/kiosk/session', {
        method: 'POST', headers: {'Content-Type': 'application/json', 'X-WebCFTV': '1'},
        body: JSON.stringify({token, renew}), credentials: 'omit',
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(data.detail || `HTTP ${r.status}`), {status: r.status});
    session = data.session;
    // troca o token das conexões em andamento para as próximas reconexões
    for (const t of tiles) if (t.player) t.player.path = wsPath(t.cam.id);
    return data;
}

async function loadConfig() {
    const r = await fetch('/api/kiosk/config', {headers: {Authorization: `Bearer ${session}`}, credentials: 'omit'});
    if (r.status === 401) throw Object.assign(new Error('Link revogado, expirado ou IP não autorizado'), {status: 401});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
}

const quality = (grid) => (grid === '1x1' ? 'main' : 'sub');
let currentGrid = '2x2';
const wsPath = (cid) => `/api/stream/ws?camera=${cid}&quality=${quality(currentGrid)}&kt=${encodeURIComponent(session)}`;

function stopAll() {
    for (const t of tiles) if (t.player) t.player.stop();
    tiles = [];
}

function render() {
    stopAll();
    const layout = config.layouts[layoutIndex % config.layouts.length];
    if (!layout) return message('Nenhum layout', 'Os layouts deste link foram excluídos. Edite o link em Administração → Links NOC.');
    currentGrid = GRIDS[layout.grid] ? layout.grid : '2x2';
    const g = GRIDS[currentGrid];
    const matrix = h('div.matrix', {style: {
        gridTemplateColumns: `repeat(${g.cols}, 1fr)`, gridTemplateRows: `repeat(${g.rows}, 1fr)`,
    }});
    for (let i = 0; i < g.cells; i++) {
        const cam = layout.cells[i] || null;
        const video = h('video', {muted: true, playsInline: true, autoplay: true});
        const state = h('span.tile-state');
        const el = h('div.tile', {class: cam ? 'tile' : 'tile empty', dataset: {fit: config.fit}},
            video,
            h('div.tile-overlay', h('div.tile-top',
                h('span.tile-label', cam ? `${cam.server} · ${cam.name}` : ''), state)));
        if (g.big && i === 0) {
            el.style.gridColumn = `1 / span ${g.big}`;
            el.style.gridRow = `1 / span ${g.big}`;
        }
        matrix.append(el);
        const t = {el, cam, player: null};
        tiles.push(t);
        if (!cam) continue;
        t.player = new CftvPlayer(video, {
            path: wsPath(cam.id),
            modes: ['webrtc', 'mse'],
            onstate: (st, info) => {
                el.dataset.state = st;
                const labels = {connecting: 'Conectando…', reconnecting: 'Reconectando…', playing: info || '',
                    offline: 'Sem sinal', denied: 'Acesso negado', error: 'Erro'};
                state.textContent = labels[st] ?? st;
            },
            onauth: () => refresh(true),
        });
        t.player.start();
    }
    const clock = h('span.kiosk-clock');
    const tick = () => { clock.textContent = fmtDateTime(new Date()); };
    tick();
    fill(root, matrix, h('div.kiosk-bar', h('span', config.layouts.length > 1 ? `${config.name} · ${layout.name}` : config.name), clock));
    clearInterval(render.clockTimer);
    render.clockTimer = setInterval(tick, 1000);
}

function scheduleRotation() {
    clearInterval(rotTimer);
    if (config.layouts.length > 1 && config.rotation_s > 0) {
        rotTimer = setInterval(() => {
            layoutIndex = (layoutIndex + 1) % config.layouts.length;
            render();
        }, config.rotation_s * 1000);
    }
}

// Recarrega a configuração: aplica edições do layout e para tudo se o link for revogado.
async function refresh(force = false) {
    try {
        if (force) await openSession(true);
        const c = await loadConfig();
        const key = JSON.stringify(c);
        if (force || key !== configKey) {
            config = c;
            configKey = key;
            layoutIndex = layoutIndex % Math.max(1, c.layouts.length);
            render();
            scheduleRotation();
        }
    } catch (e) {
        if (e.status === 401 || e.status === 403) {
            clearInterval(rotTimer);
            message('Acesso encerrado', e.message);
        }
        // falha de rede: mantém a tela e tenta de novo no próximo ciclo
    }
}

async function main() {
    if (!token) return message('Link incompleto', 'Abra o endereço completo gerado em Administração → Links NOC.');
    try {
        await openSession(false);
    } catch (e) {
        if (!e.status) {
            message('Sem conexão', 'Tentando de novo em 15 segundos…');
            return setTimeout(main, 15000);
        }
        return message('Acesso negado', e.message);
    }
    await refresh(true);
    setInterval(() => refresh(false), 60 * 1000);            // edições / revogação
    setInterval(() => openSession(true).catch(() => {}), 60 * 60 * 1000); // renova a sessão curta
    // tela cheia com um clique (navegadores exigem gesto do usuário)
    document.addEventListener('click', () => {
        if (!document.fullscreenElement) document.documentElement.requestFullscreen?.().catch(() => {});
    });
}

main();
