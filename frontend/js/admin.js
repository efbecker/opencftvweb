// Administração: servidores CFTV, câmeras, grupos, usuários/RBAC, auditoria e status.

import {api} from './api.js';
import {buildForm, clear, fill, confirmDialog, fmtDateTime, h, modal, readForm, STATUS_LABEL, toast, toastError} from './ui.js';

const ROLE_LABEL = {admin: 'Administrador', operator: 'Operador NOC', viewer: 'Visualizador'};
const TZS = ['America/Sao_Paulo', 'America/Manaus', 'America/Cuiaba', 'America/Belem', 'America/Fortaleza',
    'America/Recife', 'America/Bahia', 'America/Porto_Velho', 'America/Rio_Branco', 'America/Noronha', 'UTC'];

export class AdminView {
    constructor(root, me) {
        this.root = root;
        this.me = me;
        this.tab = 'servers';
        this.vendors = [];
        this.servers = [];
        this.groups = [];
        const tabs = [['servers', 'Servidores'], ['cameras', 'Câmeras'], ['groups', 'Grupos'], ['users', 'Usuários'], ['ldap', 'Active Directory'],
            ['kiosk', 'Links NOC'], ['tls', 'Domínio & HTTPS'], ['audit', 'Auditoria'], ['system', 'Sistema']];
        this.tabBar = h('nav.subtabs', tabs.map(([id, label]) => h('button.subtab', {
            type: 'button', dataset: {tab: id}, onclick: () => this.show(id),
        }, label)));
        this.body = h('div.admin-body');
        fill(root, h('section.admin', this.tabBar, this.body));
    }

    async init() {
        try {
            [this.vendors, this.groups] = await Promise.all([api.get('/api/servers/vendors'), api.get('/api/groups')]);
        } catch (e) {
            toastError(e);
        }
        this.show(this.tab);
    }

    show(tab) {
        this.tab = tab;
        for (const b of this.tabBar.children) b.classList.toggle('active', b.dataset.tab === tab);
        clear(this.body);
        clearInterval(this.refreshTimer);
        ({
            servers: () => this.renderServers(),
            cameras: () => this.renderCameras(),
            groups: () => this.renderGroups(),
            users: () => this.renderUsers(),
            kiosk: () => this.renderKiosk(),
            ldap: () => this.renderLdap(),
            tls: () => this.renderTls(),
            audit: () => this.renderAudit(),
            system: () => this.renderSystem(),
        })[tab]();
    }

    suspend() {
        clearInterval(this.refreshTimer);
    }

    resume() {
        this.show(this.tab);
    }

    // ================================================================ servidores
    serverFields(isEdit) {
        return [
            {type: 'section', label: 'Identificação'},
            {name: 'name', label: 'Nome do servidor', required: true, placeholder: 'CFTV03'},
            {name: 'vendor', label: 'Fabricante / protocolo', type: 'select',
                options: this.vendors.map(v => ({value: v.id, label: v.label})),
                help: 'Digifort: API 8601 e RTSP do "Servidor RTSP" (a 8600 é a porta do cliente legado).'},
            {name: 'description', label: 'Descrição', full: true},
            {name: 'location', label: 'Localidade'},
            {name: 'timezone', label: 'Fuso horário do NVR', type: 'select', options: TZS.map(t => ({value: t, label: t})),
                help: 'Usado para converter horários de gravação.'},
            {type: 'section', label: 'Rede'},
            {name: 'host', label: 'Endereço IP / Hostname', required: true, placeholder: '192.168.10.251'},
            {name: 'api_port', label: 'Porta de controle / API', type: 'number', min: 1, max: 65535, value: 80},
            {name: 'rtsp_port', label: 'Porta RTSP', type: 'number', min: 1, max: 65535, value: 554},
            {name: 'onvif_port', label: 'Porta ONVIF (opcional)', type: 'number', min: 1, max: 65535,
                help: 'Vazio = usa a porta de API.'},
            {name: 'connection_mode', label: 'Método de conexão', type: 'select', options: [
                {value: 'internal', label: 'Conexão Interna (LAN/VPN)'}, {value: 'external', label: 'Conexão Externa (WAN/NAT)'}]},
            {name: 'transport', label: 'Transporte de mídia', type: 'select', options: [
                {value: 'tcp', label: 'Unicast TCP'}, {value: 'udp', label: 'Unicast UDP'}, {value: 'multicast', label: 'Multicast'}],
                help: 'Em conexão externa o transporte é forçado para TCP.'},
            {type: 'section', label: 'Credenciais (armazenadas criptografadas)'},
            {name: 'username', label: 'Usuário', autocomplete: 'off',
                placeholder: isEdit ? '(inalterado)' : ''},
            {name: 'password', label: 'Senha', type: 'password', autocomplete: 'new-password',
                placeholder: isEdit ? '(inalterada)' : ''},
            isEdit ? {name: 'clear_credentials', label: 'Remover credenciais salvas', type: 'checkbox'} : null,
            {type: 'section', label: 'Inicialização'},
            {name: 'auto_login', label: 'Auto-Login (conectar ao abrir a interface)', type: 'checkbox', value: true},
            {name: 'auto_connect', label: 'Auto-Conectar (reconectar automaticamente)', type: 'checkbox', value: true},
            {name: 'enabled', label: 'Servidor habilitado', type: 'checkbox', value: true},
        ].filter(Boolean);
    }

    async renderServers() {
        const tbody = h('tbody');
        this.body.append(h('div.section-head', h('h3', 'Servidores CFTV'),
            h('button.btn', {type: 'button', title: 'Procurar câmeras/NVRs ONVIF na rede', onclick: () => this.scanNetwork()}, '🔍 Procurar na rede'),
            h('button.btn.btn-primary', {type: 'button', onclick: () => this.editServer()}, '+ Novo servidor')),
        h('table.table', h('thead', h('tr', ['Status', 'Nome', 'Endereço', 'API/RTSP', 'Fabricante', 'Conexão', 'Localidade', 'Ações'].map(t => h('th', t)))), tbody));
        const load = async () => {
            try {
                this.servers = await api.get('/api/servers');
            } catch (e) {
                return toastError(e);
            }
            fill(tbody, this.servers.length ? this.servers.map(s => h('tr', {class: s.enabled ? '' : 'disabled'},
                h('td', h(`span.status-pill.st-${s.status}`, STATUS_LABEL[s.status] + (s.latency_ms != null ? ` · ${s.latency_ms} ms` : ''))),
                h('td', h('strong', s.name)),
                h('td', s.host),
                h('td', `${s.api_port} / ${s.rtsp_port}`),
                h('td', (this.vendors.find(v => v.id === s.vendor) || {}).label || s.vendor),
                h('td', `${s.connection_mode === 'external' ? 'Externa' : 'Interna'} · ${s.transport.toUpperCase()}`),
                h('td', s.location || '—'),
                h('td.actions',
                    h('button.btn.btn-sm', {type: 'button', title: 'Testar conexão agora', onclick: () => this.checkServer(s)}, 'Testar'),
                    h('button.btn.btn-sm', {type: 'button', title: 'Lista os canais do equipamento (API do fabricante ou ONVIF) e importa em lote', onclick: () => this.discover(s)}, '🔍 Descobrir câmeras'),
                    h('button.btn.btn-sm', {type: 'button', onclick: () => this.editServer(s)}, 'Editar'),
                    h('button.btn.btn-sm.btn-danger', {type: 'button', onclick: () => this.deleteServer(s)}, 'Excluir'))))
                : h('tr', h('td', {colspan: 8}, h('p.muted.pad', 'Nenhum servidor cadastrado. Clique em "+ Novo servidor".'))));
        };
        await load();
        this.refreshTimer = setInterval(load, 15000);
    }

    async editServer(s, prefill = null) {
        const fields = this.serverFields(Boolean(s));
        const values = s ? {...s, username: '', password: ''}
            : {vendor: 'generic', timezone: 'America/Sao_Paulo', ...(prefill || {})};
        const form = buildForm(fields, values);
        const ok = await modal(s ? `Editar servidor ${s.name}` : 'Novo servidor CFTV', form, {
            wide: true,
            actions: [{label: 'Cancelar', value: null}, {
                label: 'Salvar', primary: true, handler: async () => {
                    const d = readForm(form, fields);
                    if (s) {
                        if (d.username === '') d.username = null;
                        if (d.password === '') d.password = null;
                        await api.put(`/api/servers/${s.id}`, d);
                    } else {
                        const r = await api.post('/api/servers', d);
                        d.id = r.id;
                    }
                    return d;
                },
            }],
        });
        if (ok) {
            toast('Servidor salvo', 'success');
            this.show('servers');
            // servidor novo: já procura as câmeras dele
            if (!s && ok.id) this.discover({id: ok.id, name: ok.name});
        }
    }

    /** Varredura WS-Discovery (ONVIF) para encontrar NVRs e câmeras na rede. */
    async scanNetwork() {
        const cidr = h('input', {type: 'text', placeholder: 'ex.: 192.168.10.0/24 (vazio = rede local do servidor)'});
        const results = h('div.scan-results', h('p.muted',
            'Sem faixa, a busca usa multicast e só encontra equipamentos no mesmo segmento de rede do servidor WebCFTV. ' +
            'Para redes roteadas ou VPN, informe a faixa (até /22).'));
        const run = async () => {
            fill(results, h('p.muted', 'Procurando… (alguns segundos)'));
            let found;
            try {
                found = await api.post('/api/servers/scan', {cidr: cidr.value.trim() || null});
            } catch (e) {
                fill(results, h('p.error', e.message));
                return false;
            }
            if (!found.length) {
                fill(results, h('p.muted', 'Nenhum equipamento ONVIF respondeu. Verifique se o ONVIF está habilitado nos ' +
                    'equipamentos e se a porta UDP 3702 não está bloqueada. Você ainda pode cadastrar manualmente.'));
                return false;
            }
            fill(results, h('table.table', h('thead', h('tr', ['IP', 'Porta', 'Nome / modelo', 'Fabricante', ''].map(t => h('th', t)))),
                h('tbody', found.map(f => h('tr',
                    h('td', f.ip), h('td', String(f.port)),
                    h('td', [f.name, f.hardware].filter(Boolean).join(' · ') || '—'),
                    h('td', (this.vendors.find(v => v.id === f.vendor) || {}).label || f.vendor),
                    h('td.actions', f.registered ? h('span.muted.small', 'já cadastrado') : h('button.btn.btn-sm.btn-primary', {
                        type: 'button', onclick: () => {
                            document.querySelector('.modal-overlay')?.remove();
                            this.editServer(null, {
                                name: (f.name || f.ip).slice(0, 64), host: f.ip, vendor: f.vendor,
                                api_port: f.port, onvif_port: f.port, location: f.location || '',
                            });
                        },
                    }, 'Adicionar')))))));
            return false;
        };
        await modal('Procurar equipamentos na rede (ONVIF)', h('div',
            h('div.form-row', h('label', 'Faixa de IPs (opcional)'), cidr), results), {
            wide: true,
            actions: [{label: 'Fechar', value: null}, {label: 'Procurar', primary: true, handler: run}],
        });
    }

    async checkServer(s) {
        try {
            const r = await api.post(`/api/servers/${s.id}/check`);
            toast(`${s.name}: ${STATUS_LABEL[r.status]}${r.latency_ms != null ? ` (${r.latency_ms} ms)` : ''} — ${r.detail}`,
                r.status === 'online' ? 'success' : r.status === 'offline' ? 'error' : 'info', 10000);
            this.show('servers');
        } catch (e) {
            toastError(e);
        }
    }

    async deleteServer(s) {
        if (!await confirmDialog(`Excluir o servidor "${s.name}" e todas as suas câmeras?`)) return;
        try {
            await api.del(`/api/servers/${s.id}`);
            toast('Servidor excluído', 'success');
            this.show('servers');
        } catch (e) {
            toastError(e);
        }
    }

    /** Descoberta automática de canais (ISAPI/CGI) ou criação manual em lote. */
    async discover(s) {
        let channels = null;
        let note = '';
        try {
            channels = await api.post(`/api/servers/${s.id}/discover`);
        } catch (e) {
            note = e.message;
        }
        const groupSel = h('select', h('option', {value: ''}, '(sem grupo)'), this.groups.map(g => h('option', {value: g.id}, g.name)));
        let content;
        let collect;
        if (channels && channels.length) {
            const rows = channels.map(c => {
                const chk = h('input', {type: 'checkbox', checked: !c.exists, disabled: c.exists});
                const name = h('input', {type: 'text', value: c.name});
                const info = [c.detail, c.has_ptz ? 'PTZ' : '', c.sub_path ? 'main + sub' : (c.main_path ? 'main' : '')]
                    .filter(Boolean).join(' · ');
                return {c, chk, name, el: h('tr', h('td', chk), h('td', String(c.channel)), h('td', name),
                    h('td.small.muted', info), h('td', c.exists ? 'já cadastrada' : ''))};
            });
            const all = h('input', {type: 'checkbox', checked: true, title: 'Marcar/desmarcar todas', onchange: (e) => {
                rows.forEach(r => { if (!r.c.exists) r.chk.checked = e.target.checked; });
            }});
            content = h('div', h('p', `${channels.length} canal(is) encontrados no equipamento.`),
                h('div.form-row', h('label', 'Grupo'), groupSel),
                h('table.table', h('thead', h('tr', h('th', all), ['Canal', 'Nome', 'Detalhes', ''].map(t => h('th', t)))),
                    h('tbody', rows.map(r => r.el))));
            collect = () => rows.filter(r => r.chk.checked && !r.c.exists).map(r => ({
                channel: r.c.channel, name: r.name.value, main_path: r.c.main_path || '', sub_path: r.c.sub_path || '',
                has_ptz: Boolean(r.c.has_ptz), onvif_profile: r.c.onvif_profile || null,
            }));
        } else {
            const count = h('input', {type: 'number', min: 1, max: 256, value: 4});
            const prefix = h('input', {type: 'text', value: 'Câmera'});
            content = h('div',
                h('p.muted', note ? `Descoberta automática indisponível: ${note}` : 'Nenhum canal retornado pelo equipamento.'),
                h('p', 'Criar canais manualmente (o caminho RTSP padrão do fabricante será usado; ajuste depois em Câmeras):'),
                s.vendor === 'generic' ? h('p.error', 'Atenção: o fabricante "Genérico" não tem caminho RTSP padrão. As câmeras criadas ' +
                    'aqui só terão vídeo depois que você informar a URL RTSP de cada uma em Administração → Câmeras → Editar. ' +
                    'Se o servidor for Hikvision, Dahua/Intelbras ou Digifort, edite o fabricante antes.') : null,
                h('div.form-grid', h('div.form-row', h('label', 'Quantidade de canais'), count),
                    h('div.form-row', h('label', 'Prefixo do nome'), prefix),
                    h('div.form-row', h('label', 'Grupo'), groupSel)));
            collect = () => Array.from({length: Number(count.value) || 0}, (_, i) => ({channel: i + 1, name: `${prefix.value} ${i + 1}`}));
        }
        const res = await modal(`Câmeras de ${s.name}`, content, {
            wide: true,
            actions: [{label: 'Cancelar', value: null}, {
                label: 'Adicionar câmeras', primary: true, handler: async () => api.post('/api/cameras/bulk', {
                    server_id: s.id, group_id: groupSel.value ? Number(groupSel.value) : null, channels: collect(),
                }),
            }],
        });
        if (res) {
            toast(`${res.created} câmera(s) adicionada(s). Elas já aparecem na árvore do Ao Vivo.`, 'success');
            if (this.tab === 'cameras') this.show('cameras');
        }
    }

    // ================================================================ câmeras
    cameraFields() {
        return [
            {name: 'server_id', label: 'Servidor', type: 'select', cast: 'int', options: this.servers.map(s => ({value: s.id, label: s.name}))},
            {name: 'channel', label: 'Canal', type: 'number', min: 0, max: 4096},
            {name: 'name', label: 'Nome', required: true},
            {name: 'group_id', label: 'Grupo', type: 'select', cast: 'int',
                options: [{value: '', label: '(sem grupo)'}, ...this.groups.map(g => ({value: g.id, label: g.name}))]},
            {name: 'main_path', label: 'RTSP principal (Main-Stream)', full: true,
                help: 'Vazio = padrão do fabricante. Aceita caminho (/Streaming/Channels/101) ou URL completa.'},
            {name: 'sub_path', label: 'RTSP secundário (Sub-Stream)', full: true, help: 'Usado nos mosaicos múltiplos.'},
            {name: 'has_ptz', label: 'Câmera PTZ', type: 'checkbox'},
            {name: 'has_audio', label: 'Possui áudio', type: 'checkbox'},
            {name: 'onvif_host', label: 'Host ONVIF da câmera (opcional)', nullable: true,
                help: 'Preencha se o PTZ for comandado direto na câmera, não pelo NVR.'},
            {name: 'onvif_port', label: 'Porta ONVIF', type: 'number', min: 1, max: 65535},
            {name: 'onvif_profile', label: 'ProfileToken ONVIF (opcional)', nullable: true},
            {name: 'sort_order', label: 'Ordem', type: 'number'},
            {name: 'enabled', label: 'Habilitada', type: 'checkbox', value: true},
        ];
    }

    async renderCameras() {
        try {
            this.servers = await api.get('/api/servers');
            this.groups = await api.get('/api/groups');
        } catch (e) {
            return toastError(e);
        }
        const filter = h('select', {onchange: () => load()}, h('option', {value: ''}, 'Todos os servidores'),
            this.servers.map(s => h('option', {value: s.id}, s.name)));
        const tbody = h('tbody');
        this.body.append(h('div.section-head', h('h3', 'Câmeras'), filter,
            h('button.btn.btn-primary', {type: 'button', onclick: () => this.editCamera()}, '+ Nova câmera')),
        h('table.table', h('thead', h('tr', ['Servidor', 'Canal', 'Nome', 'Grupo', 'PTZ', 'Áudio', 'Stream', 'Ações'].map(t => h('th', t)))), tbody));
        const load = async () => {
            const cams = await api.get('/api/cameras' + (filter.value ? `?server_id=${filter.value}` : ''));
            const srv = Object.fromEntries(this.servers.map(s => [s.id, s.name]));
            const grp = Object.fromEntries(this.groups.map(g => [g.id, g.name]));
            fill(tbody, cams.length ? cams.map(c => h('tr', {class: c.enabled ? '' : 'disabled'},
                h('td', srv[c.server_id] || c.server_id), h('td', String(c.channel)), h('td', c.name),
                h('td', grp[c.group_id] || '—'), h('td', c.has_ptz ? 'Sim' : '—'), h('td', c.has_audio ? 'Sim' : '—'),
                h('td.small', c.main_path || c.sub_path ? 'personalizado' : 'padrão'),
                h('td.actions',
                    h('button.btn.btn-sm', {type: 'button', title: 'Testa as URLs RTSP com ffprobe a partir do servidor', onclick: () => this.probeCamera(c)}, 'Testar stream'),
                    h('button.btn.btn-sm', {type: 'button', onclick: () => this.editCamera(c)}, 'Editar'),
                    h('button.btn.btn-sm.btn-danger', {type: 'button', onclick: () => this.deleteCamera(c)}, 'Excluir'))))
                : h('tr', h('td', {colspan: 8}, h('p.muted.pad', 'Nenhuma câmera. Use "Câmeras" na aba Servidores para descobrir/criar canais.'))));
        };
        load().catch(toastError);
    }

    async editCamera(c) {
        if (!this.servers.length) return toast('Cadastre um servidor primeiro', 'info');
        const fields = this.cameraFields();
        const form = buildForm(fields, c || {server_id: this.servers[0].id, channel: 1, enabled: true});
        const ok = await modal(c ? `Editar câmera ${c.name}` : 'Nova câmera', form, {
            wide: true,
            actions: [{label: 'Cancelar', value: null}, {
                label: 'Salvar', primary: true, handler: async () => {
                    const d = readForm(form, fields);
                    d.sort_order = d.sort_order || 0;
                    if (c) await api.put(`/api/cameras/${c.id}`, d);
                    else await api.post('/api/cameras', d);
                    return true;
                },
            }],
        });
        if (ok) {
            toast('Câmera salva', 'success');
            this.show('cameras');
        }
    }

    async probeCamera(c) {
        const box = h('div', h('p.muted', 'Testando as URLs RTSP a partir do servidor WebCFTV (até 15 s)…'));
        const done = api.post(`/api/cameras/${c.id}/probe`).then(r => {
            fill(box, ['main', 'sub'].map(q => {
                const x = r[q] || {};
                const streams = (x.streams || []).map(st => st.codec_type === 'video'
                    ? `vídeo ${st.codec_name} ${st.width}x${st.height}` : `${st.codec_type} ${st.codec_name}`).join(' · ');
                return h('div.probe-result',
                    h('h4', q === 'main' ? 'Main-Stream (HD)' : 'Sub-Stream (mosaico)', ' ',
                        h(x.ok ? 'span.probe-ok' : 'span.probe-bad', x.ok ? '✓ OK' : '✗ Falhou')),
                    x.url ? h('div.small', 'URL: ', h('code', x.url)) : null,
                    x.same_as_main ? h('div.small.muted', 'Sem sub-stream configurado: usa o mesmo do main.') : null,
                    streams ? h('div.small', streams) : null,
                    x.error ? h('pre', x.error) : null);
            }));
        }).catch(e => fill(box, h('p.error', e.message)));
        modal(`Diagnóstico de stream · ${c.name}`, box, {wide: true, actions: [{label: 'Fechar', value: null}]});
        await done;
    }

    async deleteCamera(c) {
        if (!await confirmDialog(`Excluir a câmera "${c.name}"?`)) return;
        try {
            await api.del(`/api/cameras/${c.id}`);
            this.show('cameras');
        } catch (e) {
            toastError(e);
        }
    }

    // ================================================================ grupos
    async renderGroups() {
        const tbody = h('tbody');
        this.body.append(h('div.section-head', h('h3', 'Grupos de câmeras'),
            h('button.btn.btn-primary', {type: 'button', onclick: () => this.editGroup()}, '+ Novo grupo')),
        h('p.muted', 'Grupos permitem liberar conjuntos de câmeras (de qualquer servidor) para usuários específicos.'),
        h('table.table', h('thead', h('tr', ['Nome', 'Descrição', 'Câmeras', 'Ações'].map(t => h('th', t)))), tbody));
        try {
            this.groups = await api.get('/api/groups');
        } catch (e) {
            return toastError(e);
        }
        fill(tbody, this.groups.map(g => h('tr', h('td', g.name), h('td', g.description || '—'), h('td', String(g.cameras)),
            h('td.actions',
                h('button.btn.btn-sm', {type: 'button', onclick: () => this.editGroup(g)}, 'Editar'),
                h('button.btn.btn-sm.btn-danger', {type: 'button', onclick: () => this.deleteGroup(g)}, 'Excluir')))));
    }

    async editGroup(g) {
        const fields = [{name: 'name', label: 'Nome', required: true}, {name: 'description', label: 'Descrição', full: true}];
        const form = buildForm(fields, g || {});
        const ok = await modal(g ? 'Editar grupo' : 'Novo grupo', form, {
            actions: [{label: 'Cancelar', value: null}, {
                label: 'Salvar', primary: true, handler: async () => {
                    const d = readForm(form, fields);
                    if (g) await api.put(`/api/groups/${g.id}`, d);
                    else await api.post('/api/groups', d);
                    return true;
                },
            }],
        });
        if (ok) this.show('groups');
    }

    async deleteGroup(g) {
        if (!await confirmDialog(`Excluir o grupo "${g.name}"? As câmeras ficarão sem grupo.`)) return;
        try {
            await api.del(`/api/groups/${g.id}`);
            this.show('groups');
        } catch (e) {
            toastError(e);
        }
    }

    // ================================================================ usuários
    async renderUsers() {
        const tbody = h('tbody');
        this.body.append(h('div.section-head', h('h3', 'Usuários e permissões'),
            h('button.btn.btn-primary', {type: 'button', onclick: () => this.editUser()}, '+ Novo usuário')),
        h('p.muted', 'Administradores acessam tudo. Operadores NOC e Visualizadores só enxergam os servidores e grupos liberados.'),
        h('table.table', h('thead', h('tr', ['Usuário', 'Nome', 'Papel', 'Acesso', 'Último login', 'Status', 'Ações'].map(t => h('th', t)))), tbody));
        let users;
        try {
            [users, this.servers, this.groups] = await Promise.all([api.get('/api/users'), api.get('/api/servers'), api.get('/api/groups')]);
        } catch (e) {
            return toastError(e);
        }
        fill(tbody, users.map(u => h('tr', {class: u.is_active ? '' : 'disabled'},
            h('td', h('strong', u.username), u.auth_source === 'ldap'
                ? h('span.badge.badge-ad', {title: u.role_from_groups ? 'Active Directory: perfil pelos grupos' : 'Active Directory: perfil fixo'}, u.role_from_groups ? 'AD' : 'AD · fixo')
                : h('span.badge.badge-local', {title: 'Senha local do WebCFTV'}, 'Local')), h('td', u.full_name || '—'), h('td', ROLE_LABEL[u.role]),
            h('td.small', u.role === 'admin' ? 'Total' : `${u.server_ids.length} servidor(es), ${u.group_ids.length} grupo(s)`),
            h('td', fmtDateTime(u.last_login_at)), h('td', u.is_active ? 'Ativo' : 'Inativo'),
            h('td.actions',
                h('button.btn.btn-sm', {type: 'button', onclick: () => this.editUser(u)}, 'Editar'),
                u.id !== this.me.id ? h('button.btn.btn-sm.btn-danger', {type: 'button', onclick: () => this.deleteUser(u)}, 'Excluir') : null))));
    }

    async editUser(u) {
        const isAd = u && u.auth_source === 'ldap';
        const fields = [
            {name: 'auth_source', label: 'Origem da senha', type: 'select', full: true, options: [
                {value: 'local', label: 'Local (senha do WebCFTV)'},
                {value: 'ldap', label: 'Active Directory (senha do domínio)'}]},
            u ? null : {name: 'username', label: 'Usuário (login)', required: true,
                help: 'Para o AD, use o login do domínio (sAMAccountName), ex.: joao.silva'},
            {name: 'full_name', label: 'Nome completo'},
            {name: 'role_from_groups', label: 'Perfil e escopo pelos grupos do AD (sobrescreve o que está abaixo a cada login)', type: 'checkbox', full: true,
                help: 'Desmarcado = perfil fixo: o AD só confere a senha e vale o perfil/escopo definidos aqui, mesmo sem grupo mapeado.'},
            {name: 'role', label: 'Papel', type: 'select', options: Object.entries(ROLE_LABEL).map(([value, label]) => ({value, label}))},
            {name: 'password', label: u ? (isAd ? 'Senha local' : 'Nova senha (opcional)') : 'Senha inicial', type: 'password', autocomplete: 'new-password',
                help: 'Mínimo 10 caracteres combinando maiúsculas, minúsculas, números e símbolos.'},
            {name: 'must_change_pw', label: 'Pedir para trocar a senha no próximo login', type: 'checkbox', value: !u},
            {name: 'is_active', label: 'Ativo', type: 'checkbox', value: true},
            {type: 'section', label: 'Servidores liberados'},
            {name: 'server_ids', label: '', type: 'multiselect', full: true, options: this.servers.map(s => ({value: s.id, label: s.name}))},
            {type: 'section', label: 'Grupos de câmeras liberados'},
            {name: 'group_ids', label: '', type: 'multiselect', full: true, options: this.groups.map(g => ({value: g.id, label: g.name}))},
        ].filter(Boolean);
        const form = buildForm(fields, u ? {...u, role_from_groups: isAd ? u.role_from_groups : false}
            : {auth_source: 'local', role: 'operator', server_ids: [], group_ids: [], role_from_groups: false});
        const rowOf = (name) => form.querySelector('#f_' + name).closest('.form-row');
        const src = form.querySelector('#f_auth_source');
        const adInfo = h('div.form-row.full.ad-check');
        if (!u) {
            const check = h('button.btn.btn-sm', {type: 'button', onclick: async () => {
                const name = form.querySelector('#f_username').value.trim();
                if (!name) return toast('Informe o usuário', 'info');
                check.disabled = true;
                try {
                    const r = await api.post('/api/ldap/lookup', {username: name});
                    const fn = form.querySelector('#f_full_name');
                    if (!fn.value) fn.value = r.display_name;
                    form.querySelector('#f_username').value = r.username;
                    fill(adInfo, h('span.ok-text', `✔ Encontrado no AD: ${r.display_name} · ${r.groups.length} grupo(s) · ` +
                        (r.role ? `pelos grupos seria ${ROLE_LABEL[r.role]}` : 'nenhum grupo mapeado')));
                } catch (e) {
                    fill(adInfo, h('span.bad-text', `✖ ${e.message}`));
                } finally {
                    check.disabled = false;
                }
            }}, '🔍 Verificar no AD');
            rowOf('username').append(check);
        }
        rowOf('full_name').after(adInfo);
        const sync = () => {
            const ad = src.value === 'ldap';
            const fromGroups = form.querySelector('#f_role_from_groups').checked;
            rowOf('role_from_groups').hidden = !ad;
            adInfo.hidden = !ad;
            // AD -> Local exige definir uma senha; nos demais casos a senha só existe para Local
            rowOf('password').hidden = ad;
            rowOf('must_change_pw').hidden = ad;
            const pw = form.querySelector('#f_password');
            if (isAd && !ad) pw.placeholder = 'obrigatória ao converter para Local';
            for (const n of ['role', 'server_ids', 'group_ids']) {
                const el = form.querySelector('#f_' + n);
                el.closest('.form-row').classList.toggle('dimmed', ad && fromGroups);
            }
        };
        src.addEventListener('change', sync);
        form.querySelector('#f_role_from_groups').addEventListener('change', sync);
        sync();
        const ok = await modal(u ? `Editar ${u.username}` : 'Novo usuário', form, {
            wide: true,
            actions: [{label: 'Cancelar', value: null}, {
                label: 'Salvar', primary: true, handler: async () => {
                    const d = readForm(form, fields);
                    if (d.auth_source === 'ldap') {
                        delete d.password;
                        delete d.must_change_pw;
                    } else {
                        delete d.role_from_groups;
                    }
                    if (u) {
                        if (!d.password) delete d.password;
                        if (isAd !== (d.auth_source === 'ldap') && !await confirmDialog(d.auth_source === 'ldap'
                            ? `Converter ${u.username} para Active Directory? A senha local deixa de valer e as sessões abertas são encerradas.`
                            : `Converter ${u.username} para Local? Ele passa a entrar com a senha definida aqui.`)) return false;
                        await api.put(`/api/users/${u.id}`, d);
                    } else await api.post('/api/users', d);
                    return true;
                },
            }],
        });
        if (ok) {
            toast('Usuário salvo', 'success');
            this.show('users');
        }
    }

    async deleteUser(u) {
        if (!await confirmDialog(`Excluir o usuário "${u.username}"?`)) return;
        try {
            await api.del(`/api/users/${u.id}`);
            this.show('users');
        } catch (e) {
            toastError(e);
        }
    }

    // ================================================================ links de quiosque (NOC sem senha)
    async renderKiosk() {
        const tbody = h('tbody');
        this.body.append(h('div.section-head', h('h3', 'Links NOC (quiosque sem senha)'),
            h('button.btn.btn-primary', {type: 'button', onclick: () => this.editKiosk()}, '+ Novo link')),
        h('p.muted', 'Gera um endereço que abre direto o modo NOC de um ou mais layouts, sem login. ' +
            'Somente visualização: sem PTZ, playback, snapshot, áudio ou administração. ' +
            'Para mudar as câmeras da tela, edite o layout: a TV atualiza sozinha em até 1 minuto.'),
        h('table.table', h('thead', h('tr', ['Nome', 'Layouts', 'Restrição de IP', 'Expira', 'Último acesso', 'Status', 'Ações']
            .map(t => h('th', t)))), tbody));
        let links;
        try {
            [links, this.kioskLayouts] = await Promise.all([api.get('/api/kiosk/links'), api.get('/api/kiosk/layouts')]);
        } catch (e) {
            return toastError(e);
        }
        const lname = (id) => {
            const l = this.kioskLayouts.find(x => x.id === id);
            return l ? l.name : `#${id} (excluído)`;
        };
        const ST = {active: 'Ativo', revoked: 'Revogado', expired: 'Expirado'};
        fill(tbody, links.map(k => h('tr', {class: k.status === 'active' ? '' : 'disabled'},
            h('td', h('strong', k.name)),
            h('td.small', k.layout_ids.map(lname).join(', ') + (k.layout_ids.length > 1 && k.rotation_s ? ` · troca a cada ${k.rotation_s}s` : '')),
            h('td.small', k.allowed_cidrs.length ? k.allowed_cidrs.join(', ') : 'Qualquer IP'),
            h('td', k.expires_at ? fmtDateTime(k.expires_at) : 'Nunca'),
            h('td.small', k.last_used_at ? `${fmtDateTime(k.last_used_at)} · ${k.last_ip || ''}` : '—'),
            h('td', ST[k.status] || k.status),
            h('td.actions',
                k.status === 'active' ? h('button.btn.btn-sm', {type: 'button', onclick: () => this.showKioskUrl(k)}, '🔗 Copiar link') : null,
                h('button.btn.btn-sm', {type: 'button', onclick: () => this.editKiosk(k)}, 'Editar'),
                k.status === 'active' ? h('button.btn.btn-sm.btn-danger', {type: 'button', onclick: () => this.revokeKiosk(k)}, 'Revogar')
                    : h('button.btn.btn-sm.btn-danger', {type: 'button', onclick: () => this.deleteKiosk(k)}, 'Excluir')))));
        if (!links.length) tbody.append(h('tr', h('td', {colspan: 7}, h('span.muted', 'Nenhum link criado.'))));
    }

    async editKiosk(k) {
        if (!this.kioskLayouts) this.kioskLayouts = await api.get('/api/kiosk/layouts').catch(() => []);
        if (!this.kioskLayouts || !this.kioskLayouts.length) {
            return toast('Salve primeiro um layout em Ao Vivo (botão 💾 Salvar) para usar no link.', 'info');
        }
        const toLocal = (iso) => {
            if (!iso) return '';
            const d = new Date(iso);
            const p = (n) => String(n).padStart(2, '0');
            return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
        };
        const fields = [
            {name: 'name', label: 'Nome (ex.: TV NOC Parede 1)', required: true, full: true},
            {type: 'section', label: 'Layouts exibidos'},
            {name: 'layout_ids', label: '', type: 'multiselect', full: true,
                options: this.kioskLayouts.map(l => ({value: l.id, label: `${l.name} (${l.grid}) · de ${l.owner}`}))},
            {name: 'rotation_s', label: 'Trocar de layout a cada (segundos)', type: 'number', min: 0, max: 3600, value: 30,
                help: 'Só vale com mais de um layout. 0 = não troca.'},
            {name: 'fit', label: 'Imagem', type: 'select', options: [
                {value: 'cover', label: 'Preencher o quadrante (sem faixas pretas)'},
                {value: 'contain', label: 'Ajustar (imagem inteira)'}]},
            {type: 'section', label: 'Segurança'},
            {name: 'allowed_cidrs', label: 'IPs ou faixas permitidas (opcional)', type: 'textarea', full: true,
                help: 'Um por linha ou separados por vírgula, ex.: 10.20.0.50 ou 10.20.0.0/24. Vazio = qualquer IP.'},
            {name: 'expires_at', label: 'Expira em (opcional)', type: 'datetime-local', nullable: true,
                help: 'Vazio = não expira. Você pode revogar a qualquer momento.'},
        ];
        const vals = k ? {...k, allowed_cidrs: k.allowed_cidrs.join('\n'), expires_at: toLocal(k.expires_at)}
            : {layout_ids: [], fit: 'cover', rotation_s: 30};
        const form = buildForm(fields, vals);
        const res = await modal(k ? `Editar link "${k.name}"` : 'Novo link NOC', form, {
            wide: true,
            actions: [{label: 'Cancelar', value: null}, {
                label: 'Salvar', primary: true, handler: async () => {
                    const d = readForm(form, fields);
                    if (!d.layout_ids.length) {
                        toast('Escolha ao menos um layout', 'info');
                        return false;
                    }
                    d.allowed_cidrs = String(d.allowed_cidrs || '').split(/[\s,;]+/).filter(Boolean);
                    d.rotation_s = d.rotation_s || 0;
                    d.expires_at = d.expires_at ? new Date(d.expires_at).toISOString() : null;
                    if (k) {
                        await api.put(`/api/kiosk/links/${k.id}`, d);
                        return {};
                    }
                    return await api.post('/api/kiosk/links', d);
                },
            }],
        });
        if (!res) return;
        this.show('kiosk');
        if (res.url) this.urlDialog(res.url);
    }

    async showKioskUrl(k) {
        try {
            const r = await api.get(`/api/kiosk/links/${k.id}/url`);
            this.urlDialog(r.url, k.name);
        } catch (e) {
            toastError(e);
        }
    }

    urlDialog(url, name) {
        const input = h('input', {type: 'text', value: url, readOnly: true, onfocus: (e) => e.target.select()});
        const copy = async () => {
            input.select();
            try {
                await navigator.clipboard.writeText(url);
            } catch {
                document.execCommand('copy');
            }
            toast('Link copiado', 'success');
        };
        modal(name ? `Link NOC · ${name}` : 'Link NOC criado', h('div.form-grid',
            h('div.form-row.full', h('label', 'Endereço para o gerenciador de telas / navegador da TV'), input),
            h('p.muted.full', 'Quem tiver este link vê as câmeras dos layouts escolhidos, sem senha. ' +
                'Trate como uma senha: se vazar, revogue e gere outro. ' +
                'A página entra em tela cheia com um clique ou com F11; em navegador de quiosque, use a opção de tela cheia dele.')), {
            wide: true,
            actions: [{label: 'Abrir', handler: () => {
                window.open(url, '_blank', 'noopener');
                return false;
            }}, {label: '📋 Copiar', primary: true, handler: async () => {
                await copy();
                return false;
            }}, {label: 'Fechar', value: null}],
        });
    }

    async revokeKiosk(k) {
        if (!await confirmDialog(`Revogar o link "${k.name}"? As telas que o usam param em até 1 minuto.`)) return;
        try {
            await api.post(`/api/kiosk/links/${k.id}/revoke`);
            this.show('kiosk');
        } catch (e) {
            toastError(e);
        }
    }

    async deleteKiosk(k) {
        if (!await confirmDialog(`Excluir o link "${k.name}"?`)) return;
        try {
            await api.del(`/api/kiosk/links/${k.id}`);
            this.show('kiosk');
        } catch (e) {
            toastError(e);
        }
    }

    // ================================================================ domínio & HTTPS
    async renderTls() {
        let st;
        try {
            st = await api.get('/api/system/tls');
        } catch (e) {
            return toastError(e);
        }
        const fmtDate = (d) => fmtDateTime(d).slice(0, 10);
        const panel = h('div.tls-panel');
        panel.append(h('h3', '🔒 Domínio & HTTPS'),
            h('p.muted', 'Envie o certificado do domínio e a chave privada. O WebCFTV valida os arquivos, ativa o HTTPS na ' +
                'porta 443 com esse domínio e redireciona todo acesso HTTP para ele. O certificado fica gravado no banco ' +
                'e volta sozinho numa reinstalação que use o mesmo banco. O acesso pelo IP continua funcionando.'));
        if (!st.helper) {
            panel.append(h('div.tls-alert', 'O auxiliar de HTTPS ainda não está instalado neste servidor. ' +
                'Rode de novo o comando curl de instalação/atualização e recarregue esta página.'));
        }
        if (st.active) {
            const days = st.days_left;
            const busy = (btn, fn) => async () => {
                btn.disabled = true;
                try {
                    await fn();
                } finally {
                    btn.disabled = false;
                }
            };
            const reBtn = h('button.btn', {type: 'button'}, '⟳ Aplicar novamente');
            reBtn.onclick = busy(reBtn, async () => {
                try {
                    const r = await api.post('/api/system/tls/reapply');
                    toast(r.message, 'success');
                    this.show('tls');
                } catch (e) {
                    toastError(e);
                }
            });
            const rmBtn = h('button.btn.btn-danger', {type: 'button'}, '🗑 Remover e voltar ao autoassinado');
            rmBtn.onclick = busy(rmBtn, async () => {
                if (!await confirmDialog(`Remover o certificado de ${st.domain}? O site volta ao certificado autoassinado ` +
                    'da instalação (o navegador vai mostrar o aviso de "Não seguro").')) return;
                try {
                    const r = await api.del('/api/system/tls');
                    toast(r.message, 'success');
                    this.show('tls');
                } catch (e) {
                    toastError(e);
                }
            });
            const kv = (k, v) => h('div', h('span.muted', `${k}: `), v);
            panel.append(h('div.tls-card',
                h('div.tls-head', h('strong.mono', `https://${st.domain}`),
                    h(`span.badge.${days < 15 ? 'badge-bad' : days < 30 ? 'badge-warn' : 'badge-ok'}`,
                        days < 0 ? 'Expirado' : 'HTTPS ativo')),
                h('div.tls-grid',
                    kv('Emitido por', st.issuer),
                    kv('Validade', h('span', `${fmtDate(st.not_before)} a ${fmtDate(st.not_after)} `,
                        h('span.muted', `(${days} dias restantes)`))),
                    kv('Nomes cobertos', h('span.mono', st.names.join(', '))),
                    kv('Enviado por', `${st.uploaded_by || '—'} em ${fmtDateTime(st.uploaded_at)}`),
                    kv('Cadeia', `${st.chain_count} certificado(s)`),
                    st.last_apply_ok === false ? kv('Última aplicação', h('span.bad-text', st.last_apply_msg)) : null),
                h('div.tls-sha.mono', `SHA-256 ${st.sha256}`),
                h('div.tls-actions', reBtn, rmBtn)));
        }

        const domain = h('input.mono', {type: 'text', value: st.domain || (/[a-z]/i.test(location.hostname) ? location.hostname : ''),
            placeholder: 'cftv.empresa.com.br', autocomplete: 'off'});
        const file = (accept) => h('input', {type: 'file', accept});
        const certIn = file('.pem,.crt,.cer,.txt'), keyIn = file('.pem,.key,.txt'), chainIn = file('.pem,.crt,.cer,.txt');
        const read = async (input, label, required) => {
            const f = input.files[0];
            if (!f) {
                if (required) throw new Error(`Selecione o arquivo de ${label}`);
                return '';
            }
            if (f.size > 64 * 1024) throw new Error(`Arquivo de ${label} grande demais`);
            const t = await f.text();
            if (!t.includes('-----BEGIN')) throw new Error(`O arquivo de ${label} não está em PEM (texto com -----BEGIN). ` +
                'Converta: openssl x509 -inform der -in cert.cer -out cert.pem');
            return t;
        };
        const go = h('button.btn.btn-primary', {type: 'button'}, '⤴ Validar e ativar HTTPS');
        go.onclick = async () => {
            go.disabled = true;
            go.textContent = 'Validando e aplicando…';
            try {
                const body = {domain: domain.value.trim(), certificate: await read(certIn, 'certificado', true),
                    private_key: await read(keyIn, 'chave privada', true), chain: await read(chainIn, 'cadeia', false)};
                const r = await api.post('/api/system/tls', body);
                toast(`${r.message}. Acesse https://${r.domain}/`, 'success');
                this.show('tls');
            } catch (e) {
                toastError(e);
            } finally {
                go.disabled = false;
                go.textContent = '⤴ Validar e ativar HTTPS';
            }
        };
        const field = (label, input, help) => h('div.form-row', h('label', label), input, help ? h('small.muted', help) : null);
        panel.append(h('h4', st.active ? 'Trocar certificado' : 'Ativar HTTPS com certificado próprio'),
            h('div.form-grid',
                h('div.form-row.full', h('label', 'Domínio'), domain,
                    h('small.muted', 'O DNS do domínio precisa apontar para este servidor e a porta 443 precisa estar liberada.')),
                field('Certificado', certIn, 'PEM ou CRT. Pode ser o fullchain (certificado + intermediários).'),
                field('Chave privada', keyIn, 'PEM/KEY sem senha.'),
                field('Cadeia intermediária (opcional)', chainIn, 'Só se o certificado acima não incluir os intermediários.')),
            h('div.tls-actions', go));
        this.body.append(panel);
    }

    // ================================================================ Active Directory / LDAP
    async renderLdap() {
        let st;
        try {
            [st, this.servers, this.groups] = await Promise.all([api.get('/api/ldap'), api.get('/api/servers'), api.get('/api/groups')]);
        } catch (e) {
            return toastError(e);
        }
        const ROLE_OPTS = [['admin', 'Administrador'], ['operator', 'Operador NOC'], ['viewer', 'Visualizador']];
        const inp = (name, attrs = {}) => h('input', {type: 'text', name, value: st[name] ?? '', autocomplete: 'off', ...attrs});
        const chk = (name, label) => h('label.chk.switch', h('input', {type: 'checkbox', name, checked: Boolean(st[name])}), ' ', label);
        const row = (label, input, help, cls = '') => h(`div.form-row${cls}`, h('label', label), input, help ? h('small.muted', help) : null);

        const f = {
            enabled: chk('enabled', 'Autenticação via AD habilitada'),
            servers: h('textarea.mono', {name: 'servers', rows: 2, placeholder: 'ldaps://ad01.empresa.local\nad02.empresa.local'}, st.servers || ''),
            starttls: chk('starttls', 'StartTLS (para ldap://389)'),
            verify: chk('verify_cert', 'Validar certificado'),
            ca: h('textarea.mono', {name: 'ca_pem', rows: 3, placeholder: '-----BEGIN CERTIFICATE-----'}, st.ca_pem || ''),
            bindDn: inp('bind_dn', {placeholder: 'CN=svc_cftv,OU=Servicos,DC=empresa,DC=local ou svc_cftv@empresa.local'}),
            bindPw: h('input', {type: 'password', name: 'bind_password', autocomplete: 'new-password',
                placeholder: st.bind_password_set ? '•••••• (mantida)' : ''}),
            userBase: inp('user_base', {placeholder: 'DC=empresa,DC=local'}),
            userFilter: inp('user_filter', {class: 'mono'}),
            groupBase: inp('group_base', {placeholder: 'DC=empresa,DC=local'}),
            timeout: h('input', {type: 'number', name: 'timeout_s', min: 1, max: 60, value: st.timeout_s || 5}),
            nested: chk('nested', 'Considerar grupos aninhados'),
            defRole: h('select', {name: 'default_role'}, [['deny', 'Negar acesso'], ...ROLE_OPTS].map(([v, l]) =>
                h('option', {value: v, selected: st.default_role === v}, l))),
        };
        const warn = h('div.tls-alert', {hidden: true});
        let maps = (st.maps || []).map(m => ({...m}));

        const collect = () => {
            const v = (el) => el.querySelector ? (el.querySelector('input') || el) : el;
            return {
                enabled: v(f.enabled).checked, servers: f.servers.value, starttls: v(f.starttls).checked,
                verify_cert: v(f.verify).checked, ca_pem: f.ca.value, bind_dn: f.bindDn.value,
                bind_password: f.bindPw.value || null, user_base: f.userBase.value, user_filter: f.userFilter.value,
                group_base: f.groupBase.value, nested: v(f.nested).checked, timeout_s: Number(f.timeout.value) || 5,
                default_role: f.defRole.value,
                maps: maps.map(m => ({group_dn: m.group_dn, role: m.role, server_ids: m.server_ids || [], group_ids: m.group_ids || []})),
            };
        };
        const refreshWarn = () => {
            const c = collect();
            const insecure = c.servers.split(/[\n,;]+/).map(x => x.trim()).filter(Boolean).filter(x => !/^ldaps:\/\//i.test(x));
            const msgs = [];
            if (insecure.length && !c.starttls) {
                msgs.push(`Há servidor sem ldaps:// e o StartTLS está desligado: a senha dos usuários trafega sem criptografia ` +
                    `(LDAP puro na porta 389). Use ldaps://${insecure[0].replace(/^ldap:\/\//i, '').split(':')[0]}:636 ou ligue o StartTLS.`);
            }
            if (!c.verify_cert) msgs.push('A validação do certificado está desligada: use só para teste.');
            warn.hidden = !msgs.length;
            fill(warn, msgs.join(' '));
        };
        for (const el of [f.servers, f.starttls, f.verify]) el.addEventListener('input', refreshWarn), el.addEventListener('change', refreshWarn);

        // ---------------- mapeamento grupo -> perfil
        const mapBody = h('div.ldap-maps');
        const mapHint = h('div.tls-alert', {hidden: true});
        const scopeText = (m) => m.role === 'admin' ? 'Tudo (administrador)'
            : `${(m.server_ids || []).length} servidor(es), ${(m.group_ids || []).length} grupo(s)`;
        const editScope = async (m) => {
            const fields = [
                {type: 'section', label: 'Servidores liberados'},
                {name: 'server_ids', label: '', type: 'multiselect', full: true, options: this.servers.map(x => ({value: x.id, label: x.name}))},
                {type: 'section', label: 'Grupos de câmeras liberados'},
                {name: 'group_ids', label: '', type: 'multiselect', full: true, options: this.groups.map(x => ({value: x.id, label: x.name}))},
            ];
            const form = buildForm(fields, m);
            const r = await modal(`Escopo de ${m.group_dn.split(',')[0]}`, form, {wide: true,
                actions: [{label: 'Cancelar', value: null}, {label: 'OK', primary: true, handler: () => readForm(form, fields)}]});
            if (r) {
                Object.assign(m, r);
                renderMaps();
            }
        };
        const renderMaps = () => {
            fill(mapBody, maps.map((m, i) => h('div.ldap-map',
                h('input.mono', {type: 'text', value: m.group_dn, oninput: (e) => { m.group_dn = e.target.value; }}),
                h('select', {onchange: (e) => { m.role = e.target.value; renderMaps(); }},
                    ROLE_OPTS.map(([v, l]) => h('option', {value: v, selected: m.role === v}, l))),
                h('button.btn.btn-sm', {type: 'button', title: 'Servidores e grupos de câmeras que este grupo enxerga',
                    disabled: m.role === 'admin', onclick: () => editScope(m)}, scopeText(m)),
                h('button.btn-icon', {type: 'button', title: 'Remover', onclick: () => { maps.splice(i, 1); renderMaps(); }}, '✕'))));
            const deny = f.defRole.value === 'deny';
            mapHint.hidden = maps.length > 0 || !deny;
            fill(mapHint, 'Nenhum grupo mapeado. Como o padrão é "Negar acesso", nenhum usuário do AD consegue entrar. ' +
                'Para mapear, use o DN completo do grupo (dica: "Buscar grupos" abaixo lista os grupos reais de um usuário, com botão para mapear).');
        };
        f.defRole.addEventListener('change', renderMaps);
        const newDn = h('input.mono', {type: 'text', placeholder: 'CN=NOC-Analistas,OU=Grupos,DC=empresa,DC=local'});
        const newRole = h('select', ROLE_OPTS.map(([v, l]) => h('option', {value: v, selected: v === 'operator'}, l)));
        const addMap = (dn, role) => {
            dn = (dn || '').trim();
            if (!dn) return;
            if (maps.some(m => m.group_dn.toLowerCase() === dn.toLowerCase())) return toast('Grupo já mapeado', 'info');
            maps.push({group_dn: dn, role, server_ids: [], group_ids: []});
            renderMaps();
            toast('Grupo adicionado: defina o escopo (servidores/grupos) e clique em Salvar', 'info');
        };

        // ---------------- testes
        const tUser = h('input', {type: 'text', placeholder: 'usuário (sAMAccountName)', autocomplete: 'off'});
        const tPw = h('input', {type: 'password', placeholder: 'senha', autocomplete: 'new-password'});
        const result = h('div.ldap-result');
        const ROLE_LABEL_ = Object.fromEntries(ROLE_OPTS);
        const showUser = (r, title) => fill(result,
            h('div', h('strong', title), ' ', r.display_name, ' ', h('span.muted.mono', `(${r.dn})`)),
            h('div', 'Perfil no WebCFTV: ', r.role ? h('strong', ROLE_LABEL_[r.role] + (r.by_default ? ' (perfil padrão)' : '')) : h('strong.bad-text', 'acesso negado (nenhum grupo mapeado)')),
            h('div.muted', `${r.groups.length} grupo(s):`),
            h('div.ldap-groups', r.groups.map(g => h('div.ldap-group', h('span.mono', g.dn),
                g.role ? h('span.badge.badge-ok', ROLE_LABEL_[g.role])
                    : h('span', ROLE_OPTS.map(([v, l]) => h('button.btn.btn-sm', {type: 'button', onclick: () => addMap(g.dn, v)}, `Mapear: ${l}`)))))));
        const call = async (btn, url, body) => {
            btn.disabled = true;
            try {
                return await api.post(url, {config: collect(), ...body});
            } catch (e) {
                fill(result, h('span.bad-text', e.message));
                return null;
            } finally {
                btn.disabled = false;
            }
        };
        const lookBtn = h('button.btn', {type: 'button'}, '🔍 Buscar grupos (sem senha)');
        lookBtn.onclick = async () => {
            if (!tUser.value.trim()) return toast('Informe o usuário', 'info');
            const r = await call(lookBtn, '/api/ldap/lookup', {username: tUser.value.trim()});
            if (r) showUser(r, 'Encontrado:');
        };
        const loginBtn = h('button.btn', {type: 'button'}, '👤 Testar login');
        loginBtn.onclick = async () => {
            if (!tUser.value.trim() || !tPw.value) return toast('Informe usuário e senha', 'info');
            const r = await call(loginBtn, '/api/ldap/test-login', {username: tUser.value.trim(), password: tPw.value});
            tPw.value = '';
            if (r) showUser(r, '✔ Login aceito pelo AD:');
        };
        const testBtn = h('button.btn', {type: 'button'}, '⚡ Testar conexão');
        testBtn.onclick = async () => {
            const r = await call(testBtn, '/api/ldap/test', {});
            if (r) {
                fill(result, h('div', h('strong', '✔ Conectado'), ` em ${r.server}${r.tls ? ' (criptografado)' : ' (SEM criptografia)'}, como `,
                    h('span.mono', r.bound_as)), r.user_base_ok === false ? h('div.bad-text', 'A base de busca de usuários não foi encontrada.') : null);
                toast('Conexão com o AD OK', 'success');
            }
        };
        const saveBtn = h('button.btn.btn-primary', {type: 'button'}, '✓ Salvar');
        saveBtn.onclick = async () => {
            saveBtn.disabled = true;
            try {
                await api.put('/api/ldap', collect());
                toast('Configuração do AD salva', 'success');
                this.show('ldap');
            } catch (e) {
                toastError(e);
            } finally {
                saveBtn.disabled = false;
            }
        };

        this.body.append(
            h('div.section-head', h('div', h('h3', 'Active Directory / LDAP'),
                h('div.muted', `Login da equipe com a conta do AD e perfil definido por grupo. ${st.ldap_users} usuário(s) do AD já entraram.`)),
            testBtn, saveBtn),
            warn,
            h('div.ldap-cols',
                h('div.tls-panel.form-grid',
                    h('div.full', f.enabled),
                    row('Servidores (um por linha, em ordem de preferência)', f.servers,
                        'Use o nome que está no certificado (ex.: ldaps://ad01.empresa.local), não o IP.', '.full'),
                    h('div.full.ldap-inline', f.starttls, f.verify),
                    row('Certificado da CA (PEM, opcional)', f.ca, 'Só se a CA do AD não for confiável pelo sistema.', '.full'),
                    row('Conta de serviço (bind DN ou UPN)', f.bindDn),
                    row('Senha da conta de serviço', f.bindPw, st.bind_password_set ? 'Em branco = mantém a atual.' : ''),
                    row('Base de busca de usuários', f.userBase, '', '.full'),
                    row('Filtro de usuário', f.userFilter, 'Precisa conter {username}.', '.full'),
                    row('Base de grupos (p/ grupos aninhados)', f.groupBase, 'Usada só com grupos aninhados. Vazia = usa o memberOf direto do usuário.'),
                    row('Timeout (s)', f.timeout),
                    h('div.full', f.nested),
                    row('Perfil para usuários sem grupo mapeado', f.defRole, '', '.full')),
                h('div.ldap-right',
                    h('div.tls-panel',
                        h('h4', 'Mapeamento de grupos → perfis'),
                        h('p.muted', 'Define o perfil de quem entra com a conta do AD. Quando o usuário pertence a vários grupos, vale o ' +
                            'perfil mais alto, e o escopo (servidores e grupos de câmeras) é a soma dos grupos. Recalculado a cada login.'),
                        mapHint, mapBody,
                        h('div.ldap-map', newDn, newRole, h('button.btn.btn-primary', {type: 'button',
                            onclick: () => { addMap(newDn.value, newRole.value); newDn.value = ''; }}, '+ Adicionar'))),
                    h('div.tls-panel',
                        h('h4', 'Testar login de um usuário'),
                        h('div.ldap-test', tUser, tPw),
                        h('div.tls-actions', lookBtn, loginBtn),
                        h('p.muted.small', 'Os testes usam o que está no formulário, mesmo antes de salvar. Usuários locais (como o admin) ' +
                            'continuam entrando com a senha local, mesmo com o AD fora do ar.'),
                        result))));
        renderMaps();
        refreshWarn();
    }

    // ================================================================ auditoria
    async renderAudit() {
        const action = h('select',
            [['', 'Todas as ações'], ['login', 'Logins'], ['server.', 'Servidores'], ['camera.', 'Câmeras'], ['user.', 'Usuários'],
                ['ptz.', 'Comandos PTZ'], ['export.', 'Exportações'], ['playback.', 'Playback'], ['snapshot', 'Snapshots'],
                ['layout.', 'Layouts'], ['kiosk.', 'Links NOC'], ['tls.', 'Domínio & HTTPS'], ['ldap.', 'Active Directory']].map(([v, l]) => h('option', {value: v}, l)));
        const from = h('input', {type: 'datetime-local'});
        const to = h('input', {type: 'datetime-local'});
        const tbody = h('tbody');
        const info = h('span.muted.small');
        let offset = 0;
        const params = () => {
            const q = new URLSearchParams();
            if (action.value) q.set('action', action.value);
            if (from.value) q.set('start', new Date(from.value).toISOString());
            if (to.value) q.set('end', new Date(to.value).toISOString());
            return q;
        };
        const load = async () => {
            const q = params();
            q.set('limit', 100);
            q.set('offset', offset);
            try {
                const r = await api.get('/api/audit?' + q);
                info.textContent = `${r.total} registro(s) · exibindo ${offset + 1}–${offset + r.items.length}`;
                fill(tbody, r.items.map(a => h('tr',
                    h('td.nowrap', fmtDateTime(a.created_at)), h('td', a.username || '—'), h('td', h('code', a.action)),
                    h('td', a.target_type ? `${a.target_type} #${a.target_id}` : '—'), h('td', a.ip || '—'),
                    h('td.small.detail', Object.keys(a.detail || {}).length ? JSON.stringify(a.detail) : ''))));
            } catch (e) {
                toastError(e);
            }
        };
        this.body.append(h('div.section-head', h('h3', 'Log de auditoria'),
            action, from, to,
            h('button.btn', {type: 'button', onclick: () => { offset = 0; load(); }}, 'Filtrar'),
            h('a.btn', {href: '#', onclick: (e) => { e.preventDefault(); location.href = '/api/audit.csv?' + params(); }}, 'Exportar CSV')),
        h('table.table', h('thead', h('tr', ['Data/hora', 'Usuário', 'Ação', 'Alvo', 'IP', 'Detalhes'].map(t => h('th', t)))), tbody),
        h('div.pager', info,
            h('button.btn.btn-sm', {type: 'button', onclick: () => { offset = Math.max(0, offset - 100); load(); }}, '‹ Anterior'),
            h('button.btn.btn-sm', {type: 'button', onclick: () => { offset += 100; load(); }}, 'Próxima ›')));
        load();
    }

    // ================================================================ sistema
    async renderSystem() {
        const box = h('div.cards');
        this.body.append(h('div.section-head', h('h3', 'Status do sistema')), box);
        const load = async () => {
            try {
                const s = await api.get('/api/system/status');
                const card = (label, value, cls = '') => h(`div.card${cls}`, h('div.card-value', String(value)), h('div.card-label', label));
                fill(box, 
                    card('Servidores', s.servers), card('Online', s.online, '.ok'), card('Latência alta', s.high_latency, '.warn'), card('Sem RTSP', s.degraded, '.warn'),
                    card('Offline', s.offline, '.bad'), card('Câmeras', s.cameras), card('Usuários ativos', s.users),
                    card('Sessões abertas', s.sessions),
                    card('Media gateway', s.media_gateway.ok ? `OK · ${s.media_gateway.active}/${s.media_gateway.streams} streams ativos` : 'INDISPONÍVEL',
                        s.media_gateway.ok ? '.ok' : '.bad'),
                    card('Versão', s.version));
            } catch (e) {
                toastError(e);
            }
        };
        await load();
        this.refreshTimer = setInterval(load, 10000);
    }
}
