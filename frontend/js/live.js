// Monitoramento ao vivo: árvore de câmeras, Matriz Virtual (mosaicos), dual-stream,
// arrastar-e-soltar, layouts salvos, rotação automática e modo NOC.

import {api} from './api.js';
import {CftvPlayer} from './player.js';
import {openPtz} from './ptz.js';
import {$, clear, confirmDialog, fill, download, fileStamp, fmtDateTime, h, modal, STATUS_LABEL, toast, toastError} from './ui.js';

export const GRIDS = {
    '1x1': {cols: 1, rows: 1, cells: 1},
    '2x2': {cols: 2, rows: 2, cells: 4},
    '3x3': {cols: 3, rows: 3, cells: 9},
    '4x4': {cols: 4, rows: 4, cells: 16},
    '1+5': {cols: 3, rows: 3, cells: 6, big: 2},
    '1+7': {cols: 4, rows: 4, cells: 8, big: 3},
};

const DND_TYPE = 'application/x-webcftv-camera';

export class LiveView {
    constructor(root, me) {
        this.root = root;
        this.me = me;
        this.can = (p) => me.permissions.includes(p);
        this.tree = [];
        this.cameras = new Map(); // id -> camera (+ server)
        this.connectedServers = new Set();
        this.grid = '2x2';
        this.cells = new Array(16).fill(null);
        this.tiles = []; // {el, video, player, cameraId, quality}
        this.layouts = [];
        this.currentLayout = null;
        this.maximized = null; // {grid, cells, index}
        this.rotation = {mode: 'off', seconds: 15, timer: null, index: 0};
        this.selectedTile = -1;
        this.build();
    }

    // ------------------------------------------------------------------ UI
    build() {
        const gridButtons = Object.keys(GRIDS).map(g => h('button.btn.btn-grid', {
            type: 'button', dataset: {grid: g}, title: `Mosaico ${g}`, onclick: () => this.setGrid(g),
        }, g));
        this.layoutSelect = h('select#layoutSelect', {title: 'Layouts salvos', onchange: e => this.loadLayout(e.target.value)});
        this.rotSelect = h('select', {title: 'Sequencial / rotação automática', onchange: () => this.setRotation()},
            h('option', {value: 'off'}, 'Rotação: desligada'),
            h('option', {value: 'cameras'}, 'Rotação: câmeras'),
            h('option', {value: 'layouts'}, 'Rotação: layouts salvos'));
        this.rotSeconds = h('input.input-sm', {
            type: 'number', min: 5, max: 3600, value: 15, title: 'Intervalo (segundos)',
            onchange: () => this.setRotation(),
        });

        this.toolbar = h('div.toolbar',
            h('div.btn-group', gridButtons),
            h('span.sep'),
            this.layoutSelect,
            h('button.btn', {type: 'button', title: 'Salvar layout', onclick: () => this.saveLayout()}, '💾 Salvar'),
            h('button.btn', {type: 'button', title: 'Excluir layout', onclick: () => this.deleteLayout()}, '🗑'),
            h('span.sep'),
            this.rotSelect, this.rotSeconds, h('span.muted', 's'),
            h('span.sep'),
            this.fitBtn = h('button.btn', {type: 'button', onclick: () => this.toggleFitAll()}),
            h('span.spacer'),
            h('button.btn', {type: 'button', title: 'Limpar mosaico', onclick: () => this.clearAll()}, 'Limpar'),
            h('button.btn.btn-primary', {type: 'button', title: 'Modo NOC / Tela cheia (F11)', onclick: () => this.toggleNoc()}, '⛶ Modo NOC'));

        this.matrix = h('div.matrix');
        this.searchInput = h('input.tree-search', {type: 'search', placeholder: 'Buscar câmera…', oninput: () => this.renderTree()});
        this.treeEl = h('div.tree');
        this.sidebar = h('aside.sidebar',
            h('div.sidebar-head', h('strong', 'Servidores e câmeras'),
                h('button.btn-icon', {type: 'button', title: 'Atualizar', onclick: () => this.loadTree()}, '⟳')),
            this.searchInput, this.treeEl,
            h('div.sidebar-hint.muted', 'Arraste uma câmera para uma célula, ou dê duplo clique para adicioná-la na próxima livre.'));

        this.nocBar = h('div.noc-bar',
            h('span.noc-clock'),
            h('button.btn', {type: 'button', onclick: () => this.toggleNoc(false)}, 'Sair do modo NOC (Esc)'));

        fill(this.root, this.sidebar, h('section.live-main', this.toolbar, this.matrix, this.nocBar));

        document.addEventListener('keydown', (e) => this.onKey(e));
        document.addEventListener('fullscreenchange', () => {
            if (!document.fullscreenElement && document.body.classList.contains('noc')) this.toggleNoc(false);
        });
        setInterval(() => {
            const c = $('.noc-clock', this.nocBar);
            if (c) c.textContent = fmtDateTime(new Date());
        }, 1000);
    }

    async init() {
        await Promise.all([this.loadTree(), this.loadLayouts()]);
        const prefs = this.me.preferences || {};
        this.applyFit();
        const def = this.layouts.find(l => l.is_default);
        if (def) {
            this.applyLayout(def);
        } else if (prefs.lastMatrix && GRIDS[prefs.lastMatrix.grid]) {
            this.cells = Object.assign(new Array(16).fill(null), prefs.lastMatrix.cells || []);
            this.setGrid(prefs.lastMatrix.grid, {keepMax: true});
        } else {
            this.setGrid('2x2');
        }
        this.statusTimer = setInterval(() => this.loadTree(true), 15000);
    }

    // ------------------------------------------------------------------ árvore
    async loadTree(silent = false) {
        try {
            this.tree = await api.get('/api/tree');
        } catch (e) {
            if (!silent) toastError(e);
            return;
        }
        this.cameras.clear();
        for (const s of this.tree) {
            if (s.auto_login) this.connectedServers.add(s.id);
            for (const c of s.cameras) this.cameras.set(c.id, {...c, server: s});
        }
        this.renderTree();
        this.refreshTileHeaders();
    }

    renderTree() {
        const q = this.searchInput.value.trim().toLowerCase();
        clear(this.treeEl);
        if (!this.tree.length) {
            this.treeEl.appendChild(h('p.muted.pad', 'Nenhum servidor disponível para o seu usuário.'));
            return;
        }
        for (const s of this.tree) {
            const connected = this.connectedServers.has(s.id);
            const cams = s.cameras.filter(c => !q || c.name.toLowerCase().includes(q) || s.name.toLowerCase().includes(q));
            if (q && !cams.length) continue;
            const open = this.openServers ? this.openServers.has(s.id) : true;
            const node = h(`div.tree-server${open ? '.open' : ''}`);
            const head = h('div.tree-server-head', {
                onclick: () => {
                    this.openServers = this.openServers || new Set(this.tree.map(x => x.id));
                    if (this.openServers.has(s.id)) this.openServers.delete(s.id);
                    else this.openServers.add(s.id);
                    node.classList.toggle('open');
                },
            },
            h('span.caret', '▸'),
            h(`span.dot.st-${s.status}`, {title: STATUS_LABEL[s.status] + (s.latency_ms != null ? ` (${s.latency_ms} ms)` : '')}),
            h('span.tree-server-name', s.name),
            h('span.muted.small', s.latency_ms != null ? `${s.latency_ms} ms` : STATUS_LABEL[s.status]));
            node.appendChild(head);
            const list = h('ul.tree-cams');
            if (!connected) {
                list.appendChild(h('li.tree-connect', h('button.btn.btn-sm', {
                    type: 'button', onclick: () => {
                        this.connectedServers.add(s.id);
                        this.renderTree();
                    },
                }, 'Conectar')));
            } else {
                for (const c of cams) {
                    list.appendChild(h('li.tree-cam', {
                        draggable: 'true',
                        title: `${s.name} / ${c.name} (canal ${c.channel})`,
                        ondragstart: (e) => {
                            e.dataTransfer.setData(DND_TYPE, String(c.id));
                            e.dataTransfer.setData('text/plain', String(c.id));
                            e.dataTransfer.effectAllowed = 'copy';
                        },
                        ondblclick: () => this.addToFirstFree(c.id),
                    }, h('span.cam-icon', c.has_ptz ? '🎮' : '📷'), h('span', c.name),
                    c.group_name ? h('span.badge', c.group_name) : null));
                }
                if (!cams.length) list.appendChild(h('li.muted.small.pad', 'Sem câmeras'));
            }
            node.appendChild(list);
            this.treeEl.appendChild(node);
        }
    }

    // ------------------------------------------------------------------ matriz
    get cellCount() {
        return GRIDS[this.grid].cells;
    }

    qualityFor() {
        // Dual-stream: sub-stream em mosaicos múltiplos, main-stream em 1x1
        return this.grid === '1x1' ? 'main' : 'sub';
    }

    setGrid(grid, {keepMax = false} = {}) {
        if (!keepMax) this.maximized = null;
        this.grid = grid;
        const g = GRIDS[grid];
        this.matrix.className = `matrix grid-${grid.replace('+', 'p')}`;
        this.matrix.style.gridTemplateColumns = `repeat(${g.cols}, 1fr)`;
        this.matrix.style.gridTemplateRows = `repeat(${g.rows}, 1fr)`;
        for (const b of this.toolbar.querySelectorAll('.btn-grid')) b.classList.toggle('active', b.dataset.grid === grid);
        this.renderMatrix();
        this.persist();
    }

    renderMatrix() {
        const n = this.cellCount;
        const g = GRIDS[this.grid];
        // Remove tiles excedentes
        while (this.tiles.length > n) this.destroyTile(this.tiles.pop());
        for (let i = 0; i < n; i++) {
            if (!this.tiles[i]) this.tiles[i] = this.createTile(i);
            const t = this.tiles[i];
            t.el.style.gridColumn = '';
            t.el.style.gridRow = '';
            if (g.big && i === 0) {
                t.el.style.gridColumn = `1 / span ${g.big}`;
                t.el.style.gridRow = `1 / span ${g.big}`;
            }
            if (t.el.parentNode !== this.matrix || this.matrix.children[i] !== t.el) {
                this.matrix.insertBefore(t.el, this.matrix.children[i] || null);
            }
            this.bindTile(i, this.cells[i]);
        }
    }

    createTile(index) {
        // os handlers leem o índice atual do dataset (tiles podem trocar de posição)
        let el;
        const idx = () => Number(el.dataset.index);
        const video = h('video', {muted: true, playsInline: true, autoplay: true});
        const label = h('span.tile-label');
        const state = h('span.tile-state');
        const volume = h('input.tile-volume', {
            type: 'range', min: 0, max: 1, step: 0.05, value: 0.8, title: 'Volume',
            oninput: (e) => {
                video.volume = Number(e.target.value);
                if (video.volume > 0 && video.muted) toggleMute();
            },
        });
        const muteBtn = h('button.btn-icon', {type: 'button', title: 'Áudio (mudo / ativo)'}, '🔇');
        const toggleMute = () => {
            video.muted = !video.muted;
            muteBtn.textContent = video.muted ? '🔇' : '🔊';
            tile.el.classList.toggle('audio-on', !video.muted);
        };
        muteBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            toggleMute();
        });
        const actions = h('div.tile-actions',
            this.can('audio') ? [muteBtn, volume] : null,
            this.can('snapshot') ? h('button.btn-icon', {
                type: 'button', title: 'Snapshot (PNG com data/hora)',
                onclick: (e) => {
                    e.stopPropagation();
                    this.snapshot(idx());
                },
            }, '📸') : null,
            this.can('ptz') ? h('button.btn-icon.ptz-btn', {
                type: 'button', title: 'Controle PTZ',
                onclick: (e) => {
                    e.stopPropagation();
                    const cam = this.cameras.get(this.cells[idx()]);
                    if (cam) openPtz(cam);
                },
            }, '🎮') : null,
            h('button.btn-icon', {
                type: 'button', title: 'Preencher / ajustar imagem nesta câmera',
                onclick: (e) => {
                    e.stopPropagation();
                    this.toggleFitCamera(this.cells[idx()]);
                },
            }, '⤡'),
            h('button.btn-icon', {
                type: 'button', title: 'Maximizar / restaurar (duplo clique)',
                onclick: (e) => {
                    e.stopPropagation();
                    this.toggleMaximize(idx());
                },
            }, '⤢'),
            h('button.btn-icon', {
                type: 'button', title: 'Remover da célula',
                onclick: (e) => {
                    e.stopPropagation();
                    this.setCell(idx(), null);
                },
            }, '✕'));
        el = h('div.tile', {
            dataset: {index},
            ondragover: (e) => {
                e.preventDefault();
                el.classList.add('drop');
            },
            ondragleave: () => el.classList.remove('drop'),
            ondrop: (e) => {
                e.preventDefault();
                el.classList.remove('drop');
                const from = e.dataTransfer.getData('application/x-webcftv-tile');
                if (from !== '') {
                    this.swapCells(Number(from), idx());
                    return;
                }
                const id = Number(e.dataTransfer.getData(DND_TYPE) || e.dataTransfer.getData('text/plain'));
                if (id && this.cameras.has(id)) this.setCell(idx(), id);
            },
            ondblclick: () => this.toggleMaximize(idx()),
            onclick: () => this.selectTile(idx()),
        },
        video,
        h('div.tile-overlay', {
            draggable: 'true',
            ondragstart: (e) => {
                if (this.cells[idx()] == null) {
                    e.preventDefault();
                    return;
                }
                e.dataTransfer.setData('application/x-webcftv-tile', String(idx()));
            },
        }, h('div.tile-top', label, state), actions),
        h('div.tile-empty', h('span', 'Arraste uma câmera aqui')));
        const tile = {el, video, label, state, player: null, cameraId: null, quality: null, muteBtn};
        return tile;
    }

    destroyTile(t) {
        if (t.player) t.player.stop();
        t.el.remove();
    }

    bindTile(index, cameraId) {
        const t = this.tiles[index];
        const quality = this.qualityFor();
        const cam = cameraId != null ? this.cameras.get(cameraId) : null;
        if (cameraId != null && !cam) cameraId = null; // câmera removida ou sem acesso
        if (t.cameraId === cameraId && t.quality === quality && (t.player || cameraId == null)) {
            this.updateTileHeader(t, cam);
            return;
        }
        if (t.player) {
            t.player.stop();
            t.player = null;
        }
        t.cameraId = cameraId;
        t.quality = quality;
        t.el.classList.toggle('empty', cameraId == null);
        t.el.classList.toggle('has-ptz', Boolean(cam && cam.has_ptz));
        this.updateTileHeader(t, cam);
        if (cameraId == null) return;
        if (!this.connectedServers.has(cam.server.id)) {
            t.state.textContent = 'Servidor não conectado';
            return;
        }
        t.player = new CftvPlayer(t.video, {
            path: `/api/stream/ws?camera=${cameraId}&quality=${quality}`,
            reconnect: cam.server.auto_connect !== false,
            onstate: (st, info) => {
                t.el.dataset.state = st;
                const labels = {connecting: 'Conectando…', reconnecting: 'Reconectando…', playing: info || '',
                    offline: 'Sem sinal', denied: 'Acesso negado', error: 'Erro'};
                let text = labels[st] ?? st;
                // mostra o motivo real (ex.: erro RTSP do go2rtc) para facilitar o diagnóstico
                if (info && st !== 'playing' && st !== 'connecting') text += ` · ${info.length > 70 ? info.slice(0, 70) + '…' : info}`;
                t.state.textContent = text;
                t.state.title = info || '';
            },
        });
        t.player.start();
    }

    updateTileHeader(t, cam) {
        t.label.textContent = cam ? `${cam.server.name} · ${cam.name}` : '';
        t.el.classList.toggle('srv-offline', Boolean(cam && cam.server.status === 'offline'));
        t.el.dataset.fit = this.fitFor(cam ? cam.id : null);
    }

    // ------------------------------------------------------------------ preencher / ajustar
    // 'cover' preenche a célula (corta as bordas); 'contain' mostra a imagem inteira (faixas pretas).
    // Padrão global em preferences.fit; exceções por câmera em preferences.fitCameras.
    get fitDefault() {
        return (this.me.preferences || {}).fit === 'contain' ? 'contain' : 'cover';
    }

    fitFor(cameraId) {
        const per = (this.me.preferences || {}).fitCameras || {};
        const v = cameraId != null ? per[cameraId] : null;
        return v === 'cover' || v === 'contain' ? v : this.fitDefault;
    }

    applyFit() {
        const fill = this.fitDefault === 'cover';
        this.fitBtn.textContent = fill ? '⇔ Preencher' : '▭ Ajustar';
        this.fitBtn.title = fill
            ? 'Imagem preenche todo o quadrante (corta as bordas). Clique para mostrar a imagem inteira.'
            : 'Imagem inteira, com faixas pretas. Clique para preencher todo o quadrante.';
        this.fitBtn.classList.toggle('active', fill);
        for (const t of this.tiles) t.el.dataset.fit = this.fitFor(t.cameraId);
    }

    toggleFitAll() {
        const fit = this.fitDefault === 'cover' ? 'contain' : 'cover';
        // o botão global vale para todas as câmeras: limpa as exceções individuais
        this.savePrefs({fit, fitCameras: {}});
    }

    toggleFitCamera(cameraId) {
        if (cameraId == null) return;
        const per = {...((this.me.preferences || {}).fitCameras || {})};
        const next = this.fitFor(cameraId) === 'cover' ? 'contain' : 'cover';
        if (next === this.fitDefault) delete per[cameraId];
        else per[cameraId] = next;
        this.savePrefs({fitCameras: per});
    }

    savePrefs(patch) {
        this.me.preferences = {...(this.me.preferences || {}), ...patch};
        this.applyFit();
        api.put('/api/auth/me/preferences', {preferences: this.me.preferences}).catch(() => {});
    }

    refreshTileHeaders() {
        this.tiles.forEach((t, i) => {
            if (this.cells[i] != null && !this.cameras.has(this.cells[i])) this.bindTile(i, null);
            else this.updateTileHeader(t, this.cameras.get(this.cells[i]));
        });
    }

    setCell(index, cameraId) {
        this.cells[index] = cameraId;
        this.bindTile(index, cameraId);
        this.persist();
    }

    swapCells(a, b) {
        if (a === b) return;
        // troca os tiles inteiros (com seus players) para não reiniciar os streams
        [this.cells[a], this.cells[b]] = [this.cells[b], this.cells[a]];
        [this.tiles[a], this.tiles[b]] = [this.tiles[b], this.tiles[a]];
        this.tiles[a].el.dataset.index = a;
        this.tiles[b].el.dataset.index = b;
        this.renderMatrix();
        this.persist();
    }

    addToFirstFree(cameraId) {
        let i = this.cells.slice(0, this.cellCount).findIndex(c => c == null);
        if (i < 0) i = this.selectedTile >= 0 ? this.selectedTile : 0;
        this.setCell(i, cameraId);
    }

    selectTile(index) {
        this.selectedTile = index;
        this.tiles.forEach((t, i) => t.el.classList.toggle('selected', i === index));
    }

    clearAll() {
        this.cells = new Array(16).fill(null);
        this.maximized = null;
        this.renderMatrix();
        this.persist();
    }

    toggleMaximize(index) {
        if (this.maximized) {
            const m = this.maximized;
            this.maximized = null;
            this.cells = m.cells;
            this.setGrid(m.grid);
            return;
        }
        const cam = this.cells[index];
        if (cam == null || this.grid === '1x1') return;
        this.maximized = {grid: this.grid, cells: [...this.cells], index};
        this.cells = new Array(16).fill(null);
        this.cells[0] = cam;
        this.setGrid('1x1', {keepMax: true}); // 1x1 => main-stream (HD)
    }

    // ------------------------------------------------------------------ snapshot
    async snapshot(index) {
        const t = this.tiles[index];
        const cam = this.cameras.get(this.cells[index]);
        if (!cam) return;
        const v = t.video;
        const name = `${cam.server.name}_${cam.name}_${fileStamp()}`.replace(/[^\w.-]+/g, '_');
        if (v.videoWidth > 0) {
            const c = document.createElement('canvas');
            c.width = v.videoWidth;
            c.height = v.videoHeight;
            const ctx = c.getContext('2d');
            ctx.drawImage(v, 0, 0);
            const text = `${cam.server.name} / ${cam.name}  ${fmtDateTime(new Date())}`;
            const fs = Math.max(14, Math.round(c.height / 32));
            ctx.font = `${fs}px sans-serif`;
            const w = ctx.measureText(text).width;
            ctx.fillStyle = 'rgba(0,0,0,.55)';
            ctx.fillRect(8, c.height - fs * 1.8, w + 16, fs * 1.5);
            ctx.fillStyle = '#fff';
            ctx.fillText(text, 16, c.height - fs * 0.7);
            c.toBlob(b => {
                if (!b) return;
                download(b, name + '.png');
                api.post(`/api/stream/snapshot/${cam.id}/log`).catch(() => {});
                toast('Snapshot salvo', 'success', 2000);
            }, 'image/png');
            return;
        }
        // Sem quadro decodificado no navegador: pede um JPEG ao media gateway
        try {
            const res = await api.raw('GET', `/api/stream/snapshot/${cam.id}?quality=main`);
            download(await res.blob(), name + '.jpg');
        } catch (e) {
            toastError(e);
        }
    }

    // ------------------------------------------------------------------ layouts
    async loadLayouts() {
        try {
            this.layouts = await api.get('/api/layouts');
        } catch {
            this.layouts = [];
        }
        fill(this.layoutSelect, h('option', {value: ''}, '— Layouts —'),
            this.layouts.map(l => h('option', {value: l.id, selected: this.currentLayout === l.id},
                `${l.name}${l.is_default ? ' ★' : ''}`)));
    }

    loadLayout(id) {
        const l = this.layouts.find(x => String(x.id) === String(id));
        if (l) this.applyLayout(l);
    }

    applyLayout(l) {
        this.currentLayout = l.id;
        this.cells = Object.assign(new Array(16).fill(null), l.cells || []);
        this.layoutSelect.value = String(l.id);
        this.setGrid(GRIDS[l.grid] ? l.grid : '2x2');
        if (l.rotation_s > 0 && this.rotation.mode === 'off') {
            this.rotSeconds.value = l.rotation_s;
        }
    }

    async saveLayout() {
        const cur = this.layouts.find(l => l.id === this.currentLayout);
        const nameIn = h('input', {type: 'text', value: cur ? cur.name : '', maxlength: 128, placeholder: 'Ex.: Portaria + Pátio'});
        const defIn = h('input', {type: 'checkbox', checked: Boolean(cur && cur.is_default)});
        const res = await modal('Salvar layout da Matriz Virtual', h('div.form-grid',
            h('div.form-row.full', h('label', 'Nome'), nameIn),
            h('div.form-row.form-row-check', h('label', 'Abrir este layout ao entrar'), defIn),
            h('p.muted.full', `Mosaico ${this.grid} com ${this.cells.slice(0, this.cellCount).filter(c => c != null).length} câmera(s).`)), {
            actions: [{label: 'Cancelar', value: null}, {label: 'Salvar', primary: true, handler: () => nameIn.value.trim() || false}],
        });
        if (!res) return;
        const base = this.maximized || {grid: this.grid, cells: this.cells};
        try {
            const r = await api.post('/api/layouts', {
                name: res, grid: base.grid, cells: base.cells.slice(0, GRIDS[base.grid].cells),
                rotation_s: this.rotation.mode !== 'off' ? Number(this.rotSeconds.value) : 0,
                is_default: defIn.checked,
            });
            this.currentLayout = r.id;
            await this.loadLayouts();
            toast('Layout salvo', 'success');
        } catch (e) {
            toastError(e);
        }
    }

    async deleteLayout() {
        const cur = this.layouts.find(l => String(l.id) === this.layoutSelect.value);
        if (!cur) return toast('Selecione um layout salvo', 'info');
        if (!await confirmDialog(`Excluir o layout "${cur.name}"?`)) return;
        try {
            await api.del(`/api/layouts/${cur.id}`);
            this.currentLayout = null;
            await this.loadLayouts();
        } catch (e) {
            toastError(e);
        }
    }

    persist() {
        clearTimeout(this.persistTimer);
        this.persistTimer = setTimeout(() => {
            const base = this.maximized || {grid: this.grid, cells: this.cells};
            const prefs = {...(this.me.preferences || {}), lastMatrix: {grid: base.grid, cells: base.cells.slice(0, 16)}};
            this.me.preferences = prefs;
            api.put('/api/auth/me/preferences', {preferences: prefs}).catch(() => {});
        }, 1500);
    }

    // ------------------------------------------------------------------ rotação
    setRotation() {
        clearInterval(this.rotation.timer);
        this.rotation.mode = this.rotSelect.value;
        this.rotation.seconds = Math.max(5, Number(this.rotSeconds.value) || 15);
        this.rotation.index = 0;
        if (this.rotation.mode === 'off') return;
        if (this.rotation.mode === 'layouts' && this.layouts.length < 2) {
            toast('Salve ao menos 2 layouts para rotacionar entre eles', 'info');
        }
        this.rotation.timer = setInterval(() => this.rotateStep(), this.rotation.seconds * 1000);
        toast(`Rotação automática a cada ${this.rotation.seconds}s`, 'info', 2000);
    }

    rotateStep() {
        if (this.rotation.mode === 'layouts') {
            if (!this.layouts.length) return;
            this.rotation.index = (this.rotation.index + 1) % this.layouts.length;
            this.applyLayout(this.layouts[this.rotation.index]);
            return;
        }
        // câmeras: percorre todas as câmeras conectadas em páginas do tamanho do mosaico
        const all = [...this.cameras.values()].filter(c => this.connectedServers.has(c.server.id)).map(c => c.id);
        if (!all.length) return;
        const n = this.cellCount;
        const pages = Math.ceil(all.length / n);
        this.rotation.index = (this.rotation.index + 1) % pages;
        const page = all.slice(this.rotation.index * n, this.rotation.index * n + n);
        this.cells = Object.assign(new Array(16).fill(null), page);
        this.renderMatrix();
    }

    // ------------------------------------------------------------------ NOC
    toggleNoc(force) {
        const on = force ?? !document.body.classList.contains('noc');
        document.body.classList.toggle('noc', on);
        if (on && !document.fullscreenElement && document.documentElement.requestFullscreen) {
            document.documentElement.requestFullscreen().catch(() => {});
        } else if (!on && document.fullscreenElement) {
            document.exitFullscreen().catch(() => {});
        }
    }

    onKey(e) {
        if (!this.root.offsetParent && !document.body.classList.contains('noc')) return;
        if (['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;
        if (e.key === 'Escape' && document.body.classList.contains('noc')) this.toggleNoc(false);
        if (e.key === 'F11') {
            e.preventDefault();
            this.toggleNoc();
        }
        const map = {'1': '1x1', '2': '2x2', '3': '3x3', '4': '4x4', '5': '1+5', '7': '1+7'};
        if (e.altKey && map[e.key]) {
            e.preventDefault();
            this.setGrid(map[e.key]);
        }
    }

    // pausa/retoma ao trocar de aba principal (economiza banda)
    suspend() {
        for (const t of this.tiles) {
            if (t.player) {
                t.player.stop();
                t.player = null;
            }
        }
    }

    resume() {
        this.tiles.forEach((t, i) => {
            t.cameraId = undefined; // força religar
            this.bindTile(i, this.cells[i]);
        });
    }
}
