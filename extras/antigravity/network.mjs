import { spawn } from 'node:child_process';
import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { Server, RequestError } from 'proxy-chain';

const owner = Number(process.env.ANTIGRAVITY_NETWORK_OWNER);
const password = process.env.ANTIGRAVITY_NETWORK_PASSWORD;
delete process.env.ANTIGRAVITY_NETWORK_PASSWORD;
delete process.env.ELECTRON_RUN_AS_NODE;
if (!password || !Number.isInteger(owner) || owner < 1) {
    throw new Error('Start this helper via the antigravity launcher');
}
const routes = spawn('/usr/bin/python3', [fileURLToPath(new URL('desktop_routes.py', import.meta.url))], {
    stdio: ['pipe', 'pipe', 'inherit'],
});
const pending = new Map();
const localUpstreams = new Map();
// HTTPS requests keep their own TLS tunnels. Give ordinary HTTP requests
// fresh upstream connections so a policy switch cannot reuse an old path.
const httpAgent = new http.Agent({ keepAlive: false });
const httpsAgent = new https.Agent({ keepAlive: false });
let sequence = 0;

function systemRoutes(url) {
    return new Promise((resolve, reject) => {
        const id = ++sequence;
        const timer = setTimeout(() => {
            pending.delete(id);
            reject(new RequestError('Desktop proxy lookup timed out', 504));
        }, 15000);
        pending.set(id, (values) => {
            clearTimeout(timer);
            resolve(values);
        });
        routes.stdin.write(JSON.stringify({ id, url }) + '\n');
    });
}

// When a PAC file offers several alternatives, skip unavailable proxy listeners
// in its stated order. DIRECT is used only when the desktop includes it.
function proxyPort(url) {
    return Number(url.port || (url.protocol === 'https:' ? 443 : url.protocol === 'http:' ? 80 : 1080));
}

function acceptsConnection(url) {
    return new Promise((resolve) => {
        const host = url.hostname.replace(/^\[|\]$/g, '');
        const port = proxyPort(url);
        const socket = net.connect({ host, port });
        const finish = (ok) => { socket.destroy(); resolve(ok); };
        socket.once('connect', () => finish(true));
        socket.once('error', () => finish(false));
        socket.setTimeout(2500, () => finish(false));
    });
}

async function chooseRoute(target) {
    const choices = await systemRoutes(target);
    for (let index = 0; index < choices.length; index++) {
        const address = choices[index];
        if (address === 'direct://') return null;
        const url = new URL(address);
        if (!['http:', 'https:', 'socks:', 'socks4:', 'socks4a:', 'socks5:', 'socks5h:'].includes(url.protocol)) continue;
        if (index + 1 < choices.length && !await acceptsConnection(url)) continue;
        // GNOME sends the destination hostname to the SOCKS proxy.
        return address.replace(/^socks(?:5)?:\/\//, 'socks5h://');
    }
    throw new RequestError('No usable route in the desktop proxy settings', 502);
}

const relay = new Server({
    host: '127.0.0.1',
    port: 0,
    async prepareRequestFunction({ connectionId, username, password: supplied, isHttp, request, hostname, port }) {
        if (username !== 'antigravity' || supplied !== password) return { requestAuthentication: true };
        const host = hostname.includes(':') && !hostname.startsWith('[') ? '[' + hostname + ']' : hostname;
        const target = isHttp ? request.url : 'https://' + host + ':' + port + '/';
        const upstreamProxyUrl = await chooseRoute(target);
        if (upstreamProxyUrl) {
            const upstream = new URL(upstreamProxyUrl);
            if (['127.0.0.1', 'localhost', '[::1]'].includes(upstream.hostname)) {
                localUpstreams.set(connectionId, proxyPort(upstream));
            } else {
                localUpstreams.delete(connectionId);
            }
        } else {
            localUpstreams.delete(connectionId);
        }
        return { upstreamProxyUrl, httpAgent, httpsAgent };
    },
});

let clients = 0;
relay.on('connectionClosed', ({ connectionId }) => localUpstreams.delete(connectionId));
relay.server.on('connection', (socket) => {
    if (++clients === 1) routes.stdin.write('{"active":true}\n');
    socket.once('close', () => {
        if (--clients === 0) routes.stdin.write('{"active":false}\n');
    });
});

let ready;
const resolverReady = new Promise((resolve) => { ready = resolve; });
createInterface({ input: routes.stdout }).on('line', (line) => {
    const event = JSON.parse(line);
    if (event.ready) {
        ready();
        return;
    }
    if (event.changed === 'desktop' || event.tun) {
        // A live TLS tunnel belongs to its old route. Close only this app's
        // streams so its next requests are evaluated against the new policy.
        relay.closeConnections();
        return;
    }
    if (event.changed === 'clash') {
        for (const [id, port] of localUpstreams) {
            if (event.ports.includes(port)) relay.closeConnection(id);
        }
        return;
    }
    const answer = pending.get(event.id);
    if (answer) {
        pending.delete(event.id);
        answer(event.routes);
    }
});

function stop() {
    routes.kill();
    process.exit(0);
}
routes.on('exit', () => process.exit(1));
routes.stdin.on('error', () => process.exit(1));
process.on('SIGTERM', stop);
process.on('SIGINT', stop);
setInterval(() => { if (process.ppid !== owner) stop(); }, 1000).unref();
await resolverReady;
await relay.listen();
process.stdout.write(String(relay.port) + '\n');
