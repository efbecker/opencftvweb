// Player de vídeo de baixa latência compatível com o protocolo WebSocket do go2rtc.
//
// Ordem de tentativa: WebRTC (< 500 ms) -> MSE (fMP4 via WebSocket) -> HLS (Safari/iOS antigos).
// A sinalização passa pelo backend (/api/stream/ws), que autentica a sessão e aplica o RBAC.

import {wsUrl} from './api.js';

const CODECS = [
    'avc1.640029', 'avc1.64002A', 'avc1.640033', // H.264 High
    'hvc1.1.6.L153.B0',                          // H.265 Main
    'mp4a.40.2', 'mp4a.40.5',                    // AAC
    'flac', 'opus',
];

const WEBRTC_TIMEOUT = 5000;
const RECONNECT_DELAY = 3000;
const STALL_TIMEOUT = 12000;

function mseClass() {
    return window.ManagedMediaSource || window.MediaSource || null;
}

export class CftvPlayer {
    /**
     * @param {HTMLVideoElement} video
     * @param {object} opts
     * @param {string} opts.path            caminho do WS (ex.: /api/stream/ws?camera=1&quality=sub)
     * @param {string[]} [opts.modes]       ['webrtc','mse','hls']
     * @param {boolean} [opts.reconnect]    reconectar automaticamente (Auto-Conectar)
     * @param {boolean} [opts.liveEdge]     ao vivo: mantém buffer curto; playback: false
     * @param {(state:string, info?:string)=>void} [opts.onstate]
     */
    constructor(video, {path, modes = ['webrtc', 'mse', 'hls'], reconnect = true, liveEdge = true, onstate = () => {},
                 onauth = () => { location.href = '/login.html'; }}) {
        this.liveEdge = liveEdge;
        this.video = video;
        this.path = path;
        this.modes = modes;
        this.reconnect = reconnect;
        this.onstate = onstate;
        this.onauth = onauth;
        this.ws = null;
        this.pc = null;
        this.ms = null;
        this.sb = null;
        this.queue = [];
        this.mode = '';
        this.stopped = true;
        this.timers = new Set();
        this.lastProgress = 0;
        video.playsInline = true;
        video.autoplay = true;
        video.muted = true; // política de autoplay; o operador habilita o áudio no tile
        this._onProgress = () => {
            this.lastProgress = Date.now();
        };
        video.addEventListener('timeupdate', this._onProgress);
    }

    later(fn, ms) {
        const t = setTimeout(() => {
            this.timers.delete(t);
            fn();
        }, ms);
        this.timers.add(t);
        return t;
    }

    start() {
        this.stopped = false;
        this.connect();
        // Watchdog: se o vídeo parar de avançar, reconecta
        this.watchdog = setInterval(() => {
            if (this.stopped || !this.mode || this.video.paused || !this.liveEdge) return;
            if (this.lastProgress && Date.now() - this.lastProgress > STALL_TIMEOUT) {
                this.restart('travado');
            }
        }, 4000);
    }

    stop() {
        this.stopped = true;
        clearInterval(this.watchdog);
        this.teardown();
        this.video.removeEventListener('timeupdate', this._onProgress);
        this.video.removeAttribute('src');
        this.video.srcObject = null;
        try {
            this.video.load();
        } catch { /* ignore */ }
    }

    teardown() {
        for (const t of this.timers) clearTimeout(t);
        this.timers.clear();
        if (this.ws) {
            this.ws.onclose = null;
            this.ws.close();
            this.ws = null;
        }
        if (this.pc) {
            this.pc.close();
            this.pc = null;
        }
        this.ms = null;
        this.sb = null;
        this.queue = [];
        this.mode = '';
    }

    restart(reason) {
        this.teardown();
        if (this.stopped) return;
        if (!this.reconnect) {
            this.onstate('offline', reason);
            return;
        }
        this.onstate('reconnecting', reason);
        this.later(() => this.connect(), RECONNECT_DELAY);
    }

    connect() {
        if (this.stopped) return;
        this.onstate('connecting');
        this.lastProgress = 0;
        const ws = new WebSocket(wsUrl(this.path));
        ws.binaryType = 'arraybuffer';
        this.ws = ws;
        ws.onopen = () => this.negotiate();
        ws.onclose = (ev) => {
            if (this.ws !== ws) return;
            this.ws = null;
            if (ev.code === 4401) {
                this.stopped = true;
                this.onauth();
                return;
            }
            if (ev.code === 4403) {
                this.stopped = true;
                this.onstate('denied', 'acesso negado');
                return;
            }
            if (ev.code === 4404) {
                // sem URL RTSP configurada: reconectar não resolve
                this.stopped = true;
                this.onstate('error', 'Câmera sem URL RTSP (ajuste em Administração → Câmeras)');
                return;
            }
            if (ev.code === 4502) {
                this.restart('media gateway (go2rtc) indisponível');
                return;
            }
            // Com WebRTC ativo o WS pode fechar sem afetar o vídeo
            if (this.mode !== 'webrtc') this.restart(this.lastError || 'conexão encerrada');
        };
        ws.onmessage = (ev) => {
            if (typeof ev.data !== 'string') {
                this.appendMSE(ev.data);
                return;
            }
            let msg;
            try {
                msg = JSON.parse(ev.data);
            } catch {
                return;
            }
            this.onMessage(msg);
        };
    }

    negotiate() {
        if (this.modes.includes('webrtc') && 'RTCPeerConnection' in window) {
            this.startWebRTC();
        } else {
            this.fallback();
        }
    }

    fallback() {
        if (this.pc) {
            this.pc.close();
            this.pc = null;
        }
        if (this.modes.includes('mse') && mseClass()) this.startMSE();
        else if (this.modes.includes('hls') && this.video.canPlayType('application/vnd.apple.mpegurl')) this.startHLS();
        else this.onstate('error', 'navegador sem suporte a WebRTC/MSE/HLS');
    }

    send(obj) {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(obj));
    }

    onMessage(msg) {
        switch (msg.type) {
            case 'webrtc/answer':
                if (this.pc) this.pc.setRemoteDescription({type: 'answer', sdp: msg.value}).catch(() => this.fallback());
                break;
            case 'webrtc/candidate':
                if (this.pc && msg.value) this.pc.addIceCandidate({candidate: msg.value, sdpMid: '0'}).catch(() => {});
                break;
            case 'mse':
                this.onMSEInit(msg.value);
                break;
            case 'hls':
                this.onHLS(msg.value);
                break;
            case 'error':
                if (this.mode === 'webrtc-pending' && String(msg.value).includes('webrtc')) this.fallback();
                else {
                    // erro do go2rtc ao abrir a fonte RTSP (ex.: "connection refused", "wrong response on DESCRIBE")
                    this.lastError = sanitize(msg.value);
                    this.onstate('error', this.lastError);
                }
                break;
        }
    }

    // ---------------- WebRTC ----------------
    async startWebRTC() {
        this.mode = 'webrtc-pending';
        const pc = new RTCPeerConnection({
            bundlePolicy: 'max-bundle',
            iceServers: [], // go2rtc anuncia candidatos próprios (LAN/WAN configurados no go2rtc.yaml)
        });
        this.pc = pc;
        pc.addTransceiver('video', {direction: 'recvonly'});
        pc.addTransceiver('audio', {direction: 'recvonly'});
        pc.onicecandidate = (ev) => {
            if (this.pc !== pc) return;
            this.send({type: 'webrtc/candidate', value: ev.candidate ? ev.candidate.candidate : ''});
        };
        pc.onconnectionstatechange = () => {
            if (this.pc !== pc) return;
            if (pc.connectionState === 'connected') {
                const tracks = pc.getReceivers().map(r => r.track).filter(Boolean);
                this.video.srcObject = new MediaStream(tracks);
                this.video.play().catch(() => {});
                this.mode = 'webrtc';
                this.onstate('playing', 'WebRTC');
                // a sinalização não é mais necessária
                if (this.ws) {
                    this.ws.onclose = null;
                    this.ws.close();
                    this.ws = null;
                }
            } else if (['failed', 'disconnected', 'closed'].includes(pc.connectionState)) {
                if (this.mode === 'webrtc') this.restart('WebRTC desconectado');
            }
        };
        try {
            const offer = await pc.createOffer();
            await pc.setLocalDescription(offer);
            this.send({type: 'webrtc/offer', value: offer.sdp});
        } catch {
            this.fallback();
            return;
        }
        this.later(() => {
            if (this.pc === pc && this.mode === 'webrtc-pending') this.fallback();
        }, WEBRTC_TIMEOUT);
    }

    // ---------------- MSE ----------------
    startMSE() {
        this.mode = 'mse-pending';
        const MS = mseClass();
        const ms = new MS();
        this.ms = ms;
        ms.addEventListener('sourceopen', () => {
            if (this.ms !== ms) return;
            const codecs = CODECS.filter(c => MS.isTypeSupported(`video/mp4; codecs="${c}"`)).join();
            this.send({type: 'mse', value: codecs});
        }, {once: true});
        if (window.ManagedMediaSource && ms instanceof window.ManagedMediaSource) {
            this.video.disableRemotePlayback = true;
            this.video.srcObject = ms;
        } else {
            this.video.srcObject = null;
            this.video.src = URL.createObjectURL(ms);
        }
        this.video.play().catch(() => {});
    }

    onMSEInit(mime) {
        if (!this.ms || this.ms.readyState !== 'open') return;
        try {
            const sb = this.ms.addSourceBuffer(mime);
            sb.mode = 'segments';
            sb.addEventListener('updateend', () => this.flushMSE());
            this.sb = sb;
            this.mode = 'mse';
            this.onstate('playing', 'MSE');
        } catch (e) {
            this.restart('codec não suportado: ' + mime);
        }
    }

    appendMSE(data) {
        if (!this.sb) return;
        this.queue.push(data);
        if (this.queue.length > 300) {
            this.restart('buffer excedido');
            return;
        }
        this.flushMSE();
    }

    flushMSE() {
        const sb = this.sb;
        if (!sb || sb.updating || !this.queue.length || !this.ms || this.ms.readyState !== 'open') return;
        const v = this.video;
        const buf = sb.buffered;
        // mantém o buffer curto (ao vivo) e persegue a borda ao vivo
        if (buf.length && this.liveEdge !== false) {
            const end = buf.end(buf.length - 1);
            const start = buf.start(0);
            if (end - start > 30 && v.currentTime - start > 15) {
                try {
                    sb.remove(start, v.currentTime - 10);
                    return;
                } catch { /* ignore */ }
            }
            if (!v.paused && end - v.currentTime > 3) v.currentTime = end - 0.5;
        }
        const data = this.queue.length === 1 ? this.queue[0] : concat(this.queue);
        this.queue = [];
        try {
            sb.appendBuffer(data);
        } catch (e) {
            if (e.name === 'QuotaExceededError' && buf.length) {
                try {
                    sb.remove(buf.start(0), v.currentTime - 2);
                } catch { /* ignore */ }
            } else this.restart('erro MSE');
        }
    }

    // ---------------- HLS ----------------
    startHLS() {
        this.mode = 'hls-pending';
        const codecs = CODECS.filter(c => this.video.canPlayType(`video/mp4; codecs="${c}"`)).join();
        this.send({type: 'hls', value: codecs});
    }

    onHLS(playlist) {
        const fixed = String(playlist).replace(/hls\//g, location.origin + '/api/stream/hls/');
        this.video.src = 'data:application/vnd.apple.mpegurl;base64,' + btoa(fixed);
        this.video.play().catch(() => {});
        this.mode = 'hls';
        this.onstate('playing', 'HLS');
    }
}

// remove credenciais de URLs em mensagens de erro
function sanitize(v) {
    return String(v || 'erro').replace(/(\w+:\/\/)[^/@\s]*@/g, '$1***@').slice(0, 300);
}

function concat(chunks) {
    const total = chunks.reduce((n, c) => n + c.byteLength, 0);
    const out = new Uint8Array(total);
    let off = 0;
    for (const c of chunks) {
        out.set(new Uint8Array(c), off);
        off += c.byteLength;
    }
    return out;
}
