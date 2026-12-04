const form = document.getElementById('loginForm');
const err = document.getElementById('loginError');

form.addEventListener('submit', async (e) => {
    e.preventDefault();
    err.hidden = true;
    const btn = form.querySelector('button');
    btn.disabled = true;
    try {
        const res = await fetch('/api/auth/login', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-WebCFTV': '1'},
            body: JSON.stringify({
                username: form.username.value,
                password: form.password.value,
                remember: document.getElementById('remember').checked,
            }),
        });
        if (!res.ok) {
            const d = await res.json().catch(() => ({}));
            throw new Error(d.detail || `Falha no login (HTTP ${res.status})`);
        }
        const next = new URLSearchParams(location.search).get('next');
        // só aceita caminhos locais (evita open redirect)
        location.href = next && next.startsWith('/') && !next.startsWith('//') ? next : '/';
    } catch (ex) {
        err.textContent = ex.message;
        err.hidden = false;
        form.password.select();
    } finally {
        btn.disabled = false;
    }
});
