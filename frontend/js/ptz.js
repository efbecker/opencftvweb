// Painel PTZ flutuante: direcionais (pan/tilt), zoom, foco, velocidade e presets.
// Os comandos são "segurar para mover": pointerdown inicia, pointerup/leave envia stop.

import {api} from './api.js';
import {clear, h, toast, toastError} from './ui.js';

let panel = null;

export function openPtz(cam) {
    if (!cam.has_ptz) {
        toast('Esta câmera não está marcada como PTZ (Administração → Câmeras)', 'info');
        return;
    }
    if (panel) panel.remove();
    const speed = h('input', {type: 'range', min: 0.1, max: 1, step: 0.1, value: 0.5, title: 'Velocidade'});
    const presetList = h('div.ptz-presets', h('span.muted.small', 'Carregando presets…'));
    let active = null; // último movimento (para o stop)

    const send = (body) => api.post(`/api/cameras/${cam.id}/ptz`, body);
    const start = (vec) => {
        const s = Number(speed.value);
        active = {pan: (vec.pan || 0) * s, tilt: (vec.tilt || 0) * s, zoom: (vec.zoom || 0) * s, focus: (vec.focus || 0) * s};
        const body = vec.focus ? {action: 'focus', focus: active.focus} : {action: 'move', ...active};
        send(body).catch(e => {
            active = null;
            toastError(e);
        });
    };
    const stop = () => {
        if (!active) return;
        const last = active;
        active = null;
        send({action: 'stop', ...last}).catch(() => {});
    };
    const hold = (label, vec, title, cls = '') => h(`button.ptz-key${cls}`, {
        type: 'button', title,
        onpointerdown: (e) => {
            e.preventDefault();
            e.target.setPointerCapture?.(e.pointerId);
            start(vec);
        },
        onpointerup: stop,
        onpointercancel: stop,
        onlostpointercapture: stop,
    }, label);

    const pad = h('div.ptz-pad',
        hold('↖', {pan: -1, tilt: 1}, 'Cima-esquerda'), hold('▲', {tilt: 1}, 'Cima'), hold('↗', {pan: 1, tilt: 1}, 'Cima-direita'),
        hold('◀', {pan: -1}, 'Esquerda'), h('span.ptz-center', '●'), hold('▶', {pan: 1}, 'Direita'),
        hold('↙', {pan: -1, tilt: -1}, 'Baixo-esquerda'), hold('▼', {tilt: -1}, 'Baixo'), hold('↘', {pan: 1, tilt: -1}, 'Baixo-direita'));

    const header = h('div.ptz-head', h('strong', `PTZ · ${cam.name}`),
        h('button.btn-icon', {type: 'button', title: 'Fechar', onclick: () => close()}, '✕'));
    panel = h('div.ptz-panel', header, pad,
        h('div.ptz-row', h('span', 'Zoom'), hold('－', {zoom: -1}, 'Zoom -', '.wide'), hold('＋', {zoom: 1}, 'Zoom +', '.wide')),
        h('div.ptz-row', h('span', 'Foco'), hold('Perto', {focus: -1}, 'Foco perto', '.wide'), hold('Longe', {focus: 1}, 'Foco longe', '.wide')),
        h('div.ptz-row', h('span', 'Velocidade'), speed),
        h('h5', 'Presets'), presetList);
    document.body.appendChild(panel);

    // arrastar o painel pelo cabeçalho
    let drag = null;
    header.addEventListener('pointerdown', (e) => {
        if (e.target.closest('button')) return;
        const r = panel.getBoundingClientRect();
        drag = {dx: e.clientX - r.left, dy: e.clientY - r.top};
        header.setPointerCapture(e.pointerId);
    });
    header.addEventListener('pointermove', (e) => {
        if (!drag) return;
        panel.style.left = Math.max(0, e.clientX - drag.dx) + 'px';
        panel.style.top = Math.max(0, e.clientY - drag.dy) + 'px';
        panel.style.right = 'auto';
    });
    header.addEventListener('pointerup', () => {
        drag = null;
    });

    // teclado: setas = pan/tilt, +/- = zoom
    const keys = {ArrowUp: {tilt: 1}, ArrowDown: {tilt: -1}, ArrowLeft: {pan: -1}, ArrowRight: {pan: 1}, '+': {zoom: 1}, '-': {zoom: -1}};
    const kd = (e) => {
        if (!keys[e.key] || e.repeat || ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;
        e.preventDefault();
        start(keys[e.key]);
    };
    const ku = (e) => {
        if (keys[e.key]) stop();
    };
    document.addEventListener('keydown', kd);
    document.addEventListener('keyup', ku);

    function close() {
        stop();
        document.removeEventListener('keydown', kd);
        document.removeEventListener('keyup', ku);
        panel.remove();
        panel = null;
    }

    api.get(`/api/cameras/${cam.id}/ptz/presets`).then(list => {
        clear(presetList);
        if (!list.length) presetList.appendChild(h('span.muted.small', 'Nenhum preset configurado'));
        for (const p of list) {
            presetList.appendChild(h('button.btn.btn-sm', {
                type: 'button', title: `Ir para ${p.name}`,
                onclick: () => send({action: 'preset', preset: String(p.token)}).catch(toastError),
            }, p.name));
        }
    }).catch(e => {
        clear(presetList).appendChild(h('span.muted.small', `Presets indisponíveis: ${e.message}`));
    });
}
