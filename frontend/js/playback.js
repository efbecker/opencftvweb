// Reprodução de gravações: busca por servidor/câmera/data, timeline com gravação
// contínua e eventos de movimento, controles de velocidade e exportação em MP4.

import {api} from './api.js';
import {CftvPlayer} from './player.js';
import {$, clear, fill, fmtBytes, fmtDateTime, fmtTime, h, pad, toast, toastError} from './ui.js';

const SPEEDS = [1, 2, 4, 8];

export class PlaybackView {
    constructor(root, me) {
        this.root = root;
        this.me = me;
        this.can = (p) => me.permissions.includes(p);
        this.tree = [];
        this.range = null; // {start: Date, end: Date}
        this.data = {segments: [], events: []};
        this.session = null; // {id, start: Date}
        this.player = null;
        this.mark = {in: null, out: null};
        this.speed = 1;
        this.build();
    }

    build() {
        const today = new Date();
        this.serverSel = h('select', {onchange: () => this.fillCameras()});
        this.cameraSel = h('select');
        this.dateIn = h('input', {type: 'date', value: `${today.getFullYear()}-${pad(today.getMonth() + 1)}-${pad(today.getDate())}`});
        this.fromIn = h('input', {type: 'time', value: '00:00', step: 60});
        this.toIn = h('input', {type: 'time', value: '23:59', step: 60});

        this.video = h('video.pb-video', {playsInline: true, muted: true});
        this.posLabel = h('span.pb-pos', '--:--:--');
        this.playBtn = h('button.btn', {type: 'button', title: 'Play / Pause', onclick: () => this.togglePlay()}, '▶');
        this.speedBtns = SPEEDS.map(s => h('button.btn.btn-speed', {
            type: 'button', dataset: {speed: s}, onclick: () => this.setSpeed(s),
        }, `${s}x`));
        this.canvas = h('canvas.timeline', {
            height: 70,
            onclick: (e) => this.onTimelineClick(e),
            onmousemove: (e) => this.onTimelineHover(e),
            onmouseleave: () => {
                this.hover = null;
                this.drawTimeline();
            },
        });
        this.markLabel = h('span.muted.small', 'Trecho: —');
        this.exportsBody = h('tbody');

        fill(this.root, 
            h('aside.sidebar.pb-filters',
                h('div.sidebar-head', h('strong', 'Buscar gravações')),
                h('div.form-grid.single',
                    h('div.form-row', h('label', 'Servidor'), this.serverSel),
                    h('div.form-row', h('label', 'Câmera'), this.cameraSel),
                    h('div.form-row', h('label', 'Data'), this.dateIn),
                    h('div.form-row', h('label', 'Hora inicial'), this.fromIn),
                    h('div.form-row', h('label', 'Hora final'), this.toIn),
                    h('button.btn.btn-primary', {type: 'button', onclick: () => this.search()}, '🔍 Buscar')),
                h('div.legend',
                    h('span', h('i.lg-rec'), ' Gravação contínua'),
                    h('span', h('i.lg-motion'), ' Movimento'),
                    h('span', h('i.lg-mark'), ' Trecho selecionado'))),
            h('section.pb-main',
                h('div.pb-stage', this.video, h('div.pb-empty', 'Selecione câmera e data e clique em Buscar. Depois clique na linha do tempo para reproduzir.')),
                h('div.pb-controls',
                    this.playBtn,
                    h('div.btn-group', this.speedBtns),
                    this.posLabel,
                    h('span.spacer'),
                    this.can('export') ? [
                        h('button.btn', {type: 'button', title: 'Marcar início do trecho', onclick: () => this.setMark('in')}, '⟦ Início'),
                        h('button.btn', {type: 'button', title: 'Marcar fim do trecho', onclick: () => this.setMark('out')}, 'Fim ⟧'),
                        this.markLabel,
                        h('button.btn.btn-primary', {type: 'button', onclick: () => this.exportClip()}, '⬇ Exportar MP4'),
                    ] : null),
                this.canvas,
                this.can('export') ? h('div.pb-exports',
                    h('div.section-head', h('h4', 'Exportações'),
                        h('button.btn.btn-sm', {type: 'button', onclick: () => this.loadExports()}, '⟳')),
                    h('table.table', h('thead', h('tr', ['Câmera', 'Início', 'Fim', 'Status', 'Tamanho', ''].map(t => h('th', t)))),
                        this.exportsBody)) : null));
        this.setSpeed(1);
        this.video.addEventListener('timeupdate', () => this.onTime());
        this.video.addEventListener('play', () => {
            this.playBtn.textContent = '⏸';
        });
        this.video.addEventListener('pause', () => {
            this.playBtn.textContent = '▶';
        });
        new ResizeObserver(() => this.drawTimeline()).observe(this.canvas);
    }

    async init() {
        try {
            this.tree = await api.get('/api/tree');
        } catch (e) {
            toastError(e);
        }
        fill(this.serverSel, this.tree.map(s => h('option', {value: s.id}, s.name)));
        this.fillCameras();
        if (this.can('export')) this.loadExports();
        this.drawTimeline();
    }

    fillCameras() {
        const s = this.tree.find(x => String(x.id) === this.serverSel.value);
        fill(this.cameraSel, (s ? s.cameras : []).map(c => h('option', {value: c.id}, `${c.channel} - ${c.name}`)));
    }

    selectCamera(cameraId) {
        for (const s of this.tree) {
            if (s.cameras.some(c => c.id === cameraId)) {
                this.serverSel.value = s.id;
                this.fillCameras();
                this.cameraSel.value = cameraId;
            }
        }
    }

    // ------------------------------------------------------------------ busca
    async search() {
        const cam = Number(this.cameraSel.value);
        if (!cam) return toast('Selecione uma câmera', 'info');
        const start = new Date(`${this.dateIn.value}T${this.fromIn.value}:00`);
        const end = new Date(`${this.dateIn.value}T${this.toIn.value}:59`);
        if (!(end > start)) return toast('Intervalo inválido', 'error');
        this.range = {start, end};
        this.data = {segments: [], events: []};
        this.mark = {in: null, out: null};
        this.updateMarkLabel();
        this.drawTimeline();
        try {
            const q = new URLSearchParams({camera_id: cam, start: start.toISOString(), end: end.toISOString()});
            this.data = await api.get('/api/playback/search?' + q);
            this.data.segments = this.data.segments.map(s => ({start: new Date(s.start), end: new Date(s.end)}));
            this.data.events = this.data.events.map(s => ({start: new Date(s.start), end: new Date(s.end), type: s.type}));
            if (!this.data.segments.length) toast('Nenhuma gravação encontrada no período', 'info');
            else toast(`${this.data.segments.length} trecho(s) de gravação encontrados`, 'success', 2500);
        } catch (e) {
            toastError(e);
        }
        this.drawTimeline();
    }

    // ------------------------------------------------------------------ reprodução
    async playAt(when) {
        const cam = Number(this.cameraSel.value);
        if (!cam) return;
        await this.stopSession();
        try {
            const end = this.range ? this.range.end : new Date(when.getTime() + 3600e3);
            const r = await api.post('/api/playback/sessions', {camera_id: cam, start: when.toISOString(), end: end.toISOString()});
            this.session = {id: r.session_id, start: when, t0: null};
        } catch (e) {
            toastError(e);
            return;
        }
        this.root.querySelector('.pb-empty').hidden = true;
        // MSE apenas: permite alterar a velocidade de reprodução no navegador
        this.player = new CftvPlayer(this.video, {
            path: `/api/stream/ws?playback=${this.session.id}`,
            modes: ['mse', 'hls'],
            reconnect: false,
            liveEdge: false,
            onstate: (st, info) => {
                if (st === 'playing') this.video.playbackRate = this.speed;
                if (st === 'offline' || st === 'error') toast(`Playback: ${info || st}`, 'error');
            },
        });
        this.player.start();
    }

    async stopSession() {
        if (this.player) {
            this.player.stop();
            this.player = null;
        }
        if (this.session) {
            api.del(`/api/playback/sessions/${this.session.id}`).catch(() => {});
            this.session = null;
        }
    }

    togglePlay() {
        if (!this.session) {
            if (this.range) this.playAt(this.data.segments[0]?.start || this.range.start);
            return;
        }
        if (this.video.paused) this.video.play().catch(() => {});
        else this.video.pause();
    }

    setSpeed(s) {
        this.speed = s;
        this.video.playbackRate = s;
        for (const b of this.speedBtns) b.classList.toggle('active', Number(b.dataset.speed) === s);
    }

    currentPosition() {
        if (!this.session) return null;
        const v = this.video;
        if (this.session.t0 == null && v.buffered.length) this.session.t0 = v.buffered.start(0);
        if (this.session.t0 == null) return this.session.start;
        return new Date(this.session.start.getTime() + (v.currentTime - this.session.t0) * 1000);
    }

    onTime() {
        const p = this.currentPosition();
        if (p) this.posLabel.textContent = fmtDateTime(p);
        this.drawTimeline();
    }

    // ------------------------------------------------------------------ timeline
    xToTime(x) {
        const {start, end} = this.range;
        const w = this.canvas.clientWidth;
        return new Date(start.getTime() + (x / w) * (end - start));
    }

    timeToX(t) {
        const {start, end} = this.range;
        return ((t - start) / (end - start)) * this.canvas.clientWidth;
    }

    onTimelineClick(e) {
        if (!this.range) return;
        const t = this.xToTime(e.offsetX);
        if (e.shiftKey && this.can('export')) {
            // Shift+clique: define início/fim do trecho para exportação
            if (!this.mark.in || this.mark.out) this.mark = {in: t, out: null};
            else this.mark.out = t;
            this.normalizeMark();
            this.drawTimeline();
            return;
        }
        this.playAt(t);
    }

    onTimelineHover(e) {
        if (!this.range) return;
        this.hover = e.offsetX;
        this.drawTimeline();
    }

    setMark(which) {
        const p = this.currentPosition();
        if (!p) return toast('Inicie a reprodução para marcar o trecho (ou use Shift+clique na linha do tempo)', 'info');
        this.mark[which] = p;
        this.normalizeMark();
        this.drawTimeline();
    }

    normalizeMark() {
        if (this.mark.in && this.mark.out && this.mark.out < this.mark.in) {
            [this.mark.in, this.mark.out] = [this.mark.out, this.mark.in];
        }
        this.updateMarkLabel();
    }

    updateMarkLabel() {
        const {in: a, out: b} = this.mark;
        this.markLabel.textContent = `Trecho: ${a ? fmtTime(a) : '—'} → ${b ? fmtTime(b) : '—'}`;
    }

    drawTimeline() {
        const c = this.canvas;
        const w = c.clientWidth;
        const hgt = c.clientHeight || 70;
        const dpr = window.devicePixelRatio || 1;
        if (c.width !== Math.round(w * dpr)) c.width = Math.round(w * dpr);
        c.height = Math.round(hgt * dpr);
        const ctx = c.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        const css = getComputedStyle(document.body);
        ctx.fillStyle = css.getPropertyValue('--bg-2') || '#1a1f29';
        ctx.fillRect(0, 0, w, hgt);
        if (!this.range) {
            ctx.fillStyle = '#7a8599';
            ctx.font = '12px sans-serif';
            ctx.fillText('Linha do tempo: faça uma busca', 10, hgt / 2);
            return;
        }
        const {start, end} = this.range;
        const span = end - start;
        // marcações de hora
        ctx.fillStyle = '#7a8599';
        ctx.strokeStyle = '#2c3442';
        ctx.font = '11px sans-serif';
        const stepH = span > 12 * 3600e3 ? 2 : span > 4 * 3600e3 ? 1 : 0.25;
        const first = new Date(start);
        first.setMinutes(0, 0, 0);
        for (let t = first.getTime(); t <= end; t += stepH * 3600e3) {
            if (t < start) continue;
            const x = this.timeToX(t);
            ctx.beginPath();
            ctx.moveTo(x, 0);
            ctx.lineTo(x, hgt);
            ctx.stroke();
            const d = new Date(t);
            ctx.fillText(`${pad(d.getHours())}:${pad(d.getMinutes())}`, x + 3, 12);
        }
        // gravação contínua
        ctx.fillStyle = '#2e9e5b';
        for (const s of this.data.segments) {
            const x1 = Math.max(0, this.timeToX(s.start));
            const x2 = Math.min(w, this.timeToX(s.end));
            if (x2 > x1) ctx.fillRect(x1, 22, Math.max(1, x2 - x1), 20);
        }
        // eventos de movimento
        ctx.fillStyle = '#e08a1e';
        for (const s of this.data.events) {
            const x1 = Math.max(0, this.timeToX(s.start));
            const x2 = Math.min(w, this.timeToX(s.end));
            if (x2 > x1) ctx.fillRect(x1, 46, Math.max(2, x2 - x1), 12);
        }
        // trecho marcado
        if (this.mark.in) {
            const x1 = this.timeToX(this.mark.in);
            const x2 = this.mark.out ? this.timeToX(this.mark.out) : x1 + 2;
            ctx.fillStyle = 'rgba(80,150,255,.30)';
            ctx.fillRect(x1, 18, Math.max(2, x2 - x1), hgt - 18);
        }
        // posição atual
        const p = this.currentPosition();
        if (p) {
            const x = this.timeToX(p);
            ctx.fillStyle = '#ff4d4f';
            ctx.fillRect(x - 1, 14, 2, hgt - 14);
        }
        if (this.hover != null) {
            const t = this.xToTime(this.hover);
            ctx.fillStyle = 'rgba(255,255,255,.6)';
            ctx.fillRect(this.hover, 14, 1, hgt - 14);
            ctx.fillStyle = '#fff';
            ctx.fillText(fmtTime(t), Math.min(this.hover + 4, w - 60), hgt - 4);
        }
    }

    // ------------------------------------------------------------------ exportação
    async exportClip() {
        const cam = Number(this.cameraSel.value);
        const {in: a, out: b} = this.mark;
        if (!cam || !a || !b) return toast('Marque início e fim do trecho (botões ou Shift+clique na linha do tempo)', 'info');
        try {
            await api.post('/api/exports', {camera_id: cam, start: a.toISOString(), end: b.toISOString()});
            toast('Exportação enfileirada. O arquivo aparecerá na lista quando estiver pronto.', 'success');
            this.loadExports();
            clearInterval(this.exportPoll);
            this.exportPoll = setInterval(() => this.loadExports(true), 5000);
        } catch (e) {
            toastError(e);
        }
    }

    async loadExports(polling = false) {
        let list;
        try {
            list = await api.get('/api/exports');
        } catch (e) {
            if (!polling) toastError(e);
            return;
        }
        const labels = {pending: 'Na fila', running: 'Processando…', done: 'Pronto', failed: 'Falhou', expired: 'Expirado'};
        fill(this.exportsBody, list.map(x => h('tr',
            h('td', x.camera_name || '—'), h('td', fmtDateTime(x.starts_at)), h('td', fmtDateTime(x.ends_at)),
            h('td', h(`span.badge.exp-${x.status}`, {title: x.error || ''}, labels[x.status] || x.status)),
            h('td', fmtBytes(x.file_size)),
            h('td', x.status === 'done' ? h('a.btn.btn-sm', {href: `/api/exports/${x.id}/download`}, 'Baixar') : null))));
        if (!list.some(x => x.status === 'pending' || x.status === 'running')) clearInterval(this.exportPoll);
    }

    suspend() {
        this.stopSession();
    }

    resume() {}
}
