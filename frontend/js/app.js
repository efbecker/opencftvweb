// Inicialização da aplicação: sessão, navegação entre Ao Vivo / Playback / Administração.

import {api} from './api.js';
import {LiveView} from './live.js';
import {PlaybackView} from './playback.js';
import {AdminView} from './admin.js';
import {$, $$, fmtDateTime, h, modal, toast, toastError} from './ui.js';

const views = {};
let current = null;
let me = null;

async function boot() {
    try {
        me = await api.get('/api/auth/me');
    } catch {
        return; // api.js já redirecionou para o login
    }
    $('#userName').textContent = me.full_name || me.username;
    $('#userRole').textContent = me.role_label;
    const can = (p) => me.permissions.includes(p);
    $$('[data-perm]').forEach(el => {
        if (!can(el.dataset.perm)) el.remove();
    });

    views.live = new LiveView($('#view-live'), me);
    if (can('playback')) views.playback = new PlaybackView($('#view-playback'), me);
    if (can('servers.manage')) views.admin = new AdminView($('#view-admin'), me);

    $$('.nav-tab').forEach(b => b.addEventListener('click', () => show(b.dataset.view)));
    $('#logoutBtn').addEventListener('click', logout);
    $('#passwordBtn').addEventListener('click', () => changePassword(false));
    if (me.auth_source === 'ldap') $('#passwordBtn').hidden = true; // senha é a do AD
    window.addEventListener('hashchange', () => show(location.hash.slice(1) || 'live'));
    setInterval(() => {
        $('#clock').textContent = fmtDateTime(new Date());
    }, 1000);

    await views.live.init();
    if (views.playback) views.playback.init();
    if (views.admin) views.admin.init();
    show(location.hash.slice(1) || 'live');
    document.body.classList.remove('loading');

    if (me.must_change_pw) changePassword(true);
}

function show(name) {
    if (!views[name]) name = 'live';
    if (current === name) return;
    if (current && views[current]) views[current].suspend?.();
    current = name;
    $$('.view').forEach(v => {
        v.hidden = v.id !== `view-${name}`;
    });
    $$('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.view === name));
    if (location.hash.slice(1) !== name) history.replaceState(null, '', '#' + name);
    if (views[name].resumed) views[name].resume?.();
    views[name].resumed = true;
}

async function logout() {
    try {
        await api.post('/api/auth/logout');
    } catch { /* ignore */ }
    location.href = '/login.html';
}

async function changePassword(forced) {
    const cur = h('input', {type: 'password', autocomplete: 'current-password'});
    const n1 = h('input', {type: 'password', autocomplete: 'new-password'});
    const n2 = h('input', {type: 'password', autocomplete: 'new-password'});
    const ok = await modal(forced ? 'Defina uma nova senha' : 'Alterar senha', h('div.form-grid.single',
        forced ? h('p.muted', 'Por segurança, troque a senha temporária antes de continuar.') : null,
        h('div.form-row', h('label', 'Senha atual'), cur),
        h('div.form-row', h('label', 'Nova senha'), n1),
        h('div.form-row', h('label', 'Confirmar nova senha'), n2),
        h('small.muted', 'Mínimo 10 caracteres, combinando maiúsculas, minúsculas, números e símbolos.')), {
        actions: [forced ? null : {label: 'Cancelar', value: null}, {
            label: 'Salvar', primary: true, handler: async () => {
                if (n1.value !== n2.value) throw new Error('As senhas não conferem');
                await api.post('/api/auth/password', {current_password: cur.value, new_password: n1.value});
                return true;
            },
        }].filter(Boolean),
    });
    if (ok) toast('Senha alterada', 'success');
    else if (forced) changePassword(true);
}

window.addEventListener('unhandledrejection', (e) => {
    if (e.reason && e.reason.status !== 401) toastError(e.reason);
});

boot();
