// Utilitários de interface: criação de elementos, toasts, modais e formatação.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/**
 * Cria um elemento: h('div.classe#id', {attr: v, onclick: fn}, filhos...)
 * Textos são sempre inseridos como nós de texto (sem innerHTML => sem XSS).
 */
export function h(tag, attrs = {}, ...children) {
    const m = tag.match(/^([a-z0-9-]+)?((?:[.#][\w-]+)*)$/i);
    const el = document.createElement(m[1] || 'div');
    for (const part of (m[2] || '').match(/[.#][\w-]+/g) || []) {
        if (part[0] === '.') el.classList.add(part.slice(1));
        else el.id = part.slice(1);
    }
    if (attrs && (typeof attrs !== 'object' || attrs instanceof Node || Array.isArray(attrs))) {
        children.unshift(attrs);
        attrs = {};
    }
    for (const [k, v] of Object.entries(attrs || {})) {
        if (v === undefined || v === null || v === false) continue;
        if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else if (k === 'class') el.className = v;
        else if (k === 'dataset') Object.assign(el.dataset, v);
        else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
        else if (k in el && typeof v !== 'string') el[k] = v;
        else el.setAttribute(k, v === true ? '' : v);
    }
    for (const c of children.flat(Infinity)) {
        if (c === null || c === undefined || c === false) continue;
        el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
}

export function clear(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
    return el;
}

// ---------------- Toasts ----------------
export function toast(msg, type = 'info', ms = 4000) {
    let box = $('#toasts');
    if (!box) {
        box = h('div#toasts');
        document.body.appendChild(box);
    }
    const t = h(`div.toast.toast-${type}`, {role: 'status'}, msg);
    box.appendChild(t);
    setTimeout(() => t.classList.add('hide'), ms);
    setTimeout(() => t.remove(), ms + 400);
}

export const toastError = (e) => toast(e && e.message ? e.message : String(e), 'error', 6000);

// ---------------- Modal ----------------
export function modal(title, content, {actions = [], wide = false} = {}) {
    return new Promise(resolve => {
        const close = (val) => {
            overlay.remove();
            document.removeEventListener('keydown', onKey);
            resolve(val);
        };
        const onKey = (e) => {
            if (e.key === 'Escape') close(null);
        };
        const footer = h('div.modal-footer',
            actions.map(a => h(`button.btn${a.primary ? '.btn-primary' : ''}${a.danger ? '.btn-danger' : ''}`, {
                type: 'button',
                onclick: async () => {
                    if (a.handler) {
                        try {
                            const r = await a.handler();
                            if (r === false) return;
                            close(r === undefined ? a.value : r);
                        } catch (e) {
                            toastError(e);
                        }
                    } else close(a.value);
                },
            }, a.label)));
        const dialog = h(`div.modal${wide ? '.modal-wide' : ''}`, {role: 'dialog', 'aria-modal': 'true'},
            h('div.modal-header', h('h3', title), h('button.btn-icon', {
                type: 'button', title: 'Fechar', onclick: () => close(null),
            }, '✕')),
            h('div.modal-body', content),
            actions.length ? footer : null);
        const overlay = h('div.modal-overlay', {
            onmousedown: (e) => {
                if (e.target === overlay) close(null);
            },
        }, dialog);
        document.body.appendChild(overlay);
        document.addEventListener('keydown', onKey);
        const first = dialog.querySelector('input, select, textarea');
        if (first) first.focus();
    });
}

export function confirmDialog(message, {danger = true, ok = 'Confirmar'} = {}) {
    return modal('Confirmação', h('p', message), {
        actions: [{label: 'Cancelar', value: false}, {label: ok, value: true, primary: !danger, danger}],
    }).then(Boolean);
}

// ---------------- Formulários ----------------
/**
 * Gera um formulário a partir de uma lista de campos.
 * campo: {name, label, type: text|password|number|select|checkbox|textarea|multiselect, options, value, ...}
 */
export function buildForm(fields, values = {}) {
    const form = h('form.form-grid', {onsubmit: e => e.preventDefault()});
    for (const f of fields) {
        if (f.type === 'section') {
            form.appendChild(h('h4.form-section', f.label));
            continue;
        }
        const id = 'f_' + f.name;
        const val = values[f.name] ?? f.value ?? '';
        let input;
        if (f.type === 'select') {
            input = h('select', {id, name: f.name},
                f.options.map(o => h('option', {value: o.value, selected: String(o.value) === String(val)}, o.label)));
        } else if (f.type === 'multiselect') {
            const sel = new Set((val || []).map(String));
            input = h('div.multiselect', {id, dataset: {name: f.name}},
                f.options.length ? f.options.map(o => h('label.chk',
                    h('input', {type: 'checkbox', value: o.value, checked: sel.has(String(o.value))}), ' ', o.label))
                    : h('span.muted', 'Nenhum item cadastrado'));
        } else if (f.type === 'checkbox') {
            input = h('input', {id, name: f.name, type: 'checkbox', checked: Boolean(values[f.name] ?? f.value)});
        } else if (f.type === 'textarea') {
            input = h('textarea', {id, name: f.name, rows: 3}, val);
        } else {
            input = h('input', {
                id, name: f.name, type: f.type || 'text', value: val, placeholder: f.placeholder || '',
                required: f.required, min: f.min, max: f.max, autocomplete: f.autocomplete || 'off',
            });
        }
        const row = h(`div.form-row${f.type === 'checkbox' ? '.form-row-check' : ''}${f.full ? '.full' : ''}`,
            h('label', {for: id}, f.label), input, f.help ? h('small.muted', f.help) : null);
        form.appendChild(row);
    }
    return form;
}

export function readForm(form, fields) {
    const out = {};
    for (const f of fields) {
        if (f.type === 'section') continue;
        const el = form.querySelector('#f_' + f.name);
        if (!el) continue;
        if (f.type === 'checkbox') out[f.name] = el.checked;
        else if (f.type === 'multiselect') {
            out[f.name] = [...el.querySelectorAll('input:checked')].map(i => Number(i.value));
        } else if (f.type === 'number') out[f.name] = el.value === '' ? null : Number(el.value);
        else if (f.nullable && el.value === '') out[f.name] = null;
        else out[f.name] = el.value;
        if (f.cast === 'int' && out[f.name] !== null && out[f.name] !== '') out[f.name] = Number(out[f.name]);
        if (f.cast === 'int' && out[f.name] === '') out[f.name] = null;
    }
    return out;
}

// ---------------- Formatação ----------------
export const pad = (n, l = 2) => String(n).padStart(l, '0');

export function fmtDateTime(d) {
    if (!d) return '—';
    d = d instanceof Date ? d : new Date(d);
    return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtTime(d) {
    d = d instanceof Date ? d : new Date(d);
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fileStamp(d = new Date()) {
    return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
}

// valor para <input type="datetime-local"> no fuso do navegador
export function toLocalInput(d) {
    d = d instanceof Date ? d : new Date(d);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtBytes(n) {
    if (!n) return '—';
    const u = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) {
        n /= 1024;
        i++;
    }
    return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}

export const STATUS_LABEL = {online: 'Online', offline: 'Offline', high_latency: 'Latência Alta', degraded: 'Sem RTSP', unknown: 'Verificando'};

export function download(blob, filename) {
    const a = h('a', {href: URL.createObjectURL(blob), download: filename});
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
        URL.revokeObjectURL(a.href);
        a.remove();
    }, 1000);
}

/** Limpa o elemento e adiciona os filhos (aceita arrays aninhados, ignora null/false). */
export function fill(el, ...children) {
    clear(el);
    for (const c of children.flat(Infinity)) {
        if (c === null || c === undefined || c === false) continue;
        el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
}
