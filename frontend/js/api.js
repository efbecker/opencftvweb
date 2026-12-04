// Cliente da API REST. Todas as requisições levam o cookie de sessão (HttpOnly)
// e o cabeçalho anti-CSRF exigido pelo backend em métodos que alteram estado.

export class ApiError extends Error {
    constructor(status, message) {
        super(message);
        this.status = status;
    }
}

async function request(method, path, body, {raw = false} = {}) {
    const opts = {
        method,
        credentials: 'same-origin',
        headers: {'X-WebCFTV': '1'},
    };
    if (body !== undefined) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    if (res.status === 401 && !path.startsWith('/api/auth/login')) {
        location.href = '/login.html?next=' + encodeURIComponent(location.pathname + location.hash);
        throw new ApiError(401, 'Sessão expirada');
    }
    if (raw) {
        if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
        return res;
    }
    let data = null;
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) data = await res.json();
    if (!res.ok) {
        let msg = `HTTP ${res.status}`;
        if (data && data.detail) {
            msg = Array.isArray(data.detail)
                ? data.detail.map(d => `${(d.loc || []).slice(-1)[0]}: ${d.msg}`).join('; ')
                : data.detail;
        }
        throw new ApiError(res.status, msg);
    }
    return data;
}

export const api = {
    get: (p) => request('GET', p),
    post: (p, b = {}) => request('POST', p, b),
    put: (p, b = {}) => request('PUT', p, b),
    del: (p) => request('DELETE', p),
    raw: (method, p, b) => request(method, p, b, {raw: true}),
};

export function wsUrl(path) {
    return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + path;
}
