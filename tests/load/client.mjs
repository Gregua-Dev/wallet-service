import http from 'node:http';
import {setTimeout as delay} from 'node:timers/promises';

const [mode, count, seconds, ...ports] = process.argv.slice(2);
const clients = Number(count);
const agent = new http.Agent({keepAlive: true, maxSockets: clients, scheduling: 'fifo'});
const started = performance.now();
const deadline = started + 1000 * Number(seconds);
const buckets = new Map();
const errors = [];
let next = 0;

function send(port, user, path) {
    return new Promise(resolve => {
        const post = path !== '/wallet';
        const startMs = Date.now();
        let connected = false;
        let localPort;
        let failed = false;
        function failure(error, stage) {
            if (failed) return;
            failed = true;
            const code = error.code || 'timeout';
            errors.push({startMs, endMs: Date.now(), port, path, stage, code,
                         message: error.message, syscall: error.syscall, localPort,
                         connected, reused: req.reusedSocket, responseStarted: !!req.res});
            resolve(['transport', code]);
        }
        const req = http.request({
            host: '127.0.0.1', port, agent, path: '/api' + path,
            method: post ? 'POST' : 'GET',
            headers: {Authorization: 'Bearer ' + (user === 1 ? 'one' : 'two'),
                      'Content-Type': 'application/json'}
        }, res => {
            let body = '';
            res.on('data', chunk => { body += chunk; });
            res.on('error', e => failure(e, 'response'));
            res.on('end', () => {
                try { resolve([String(res.statusCode), JSON.parse(body).code]); }
                catch { resolve([String(res.statusCode), 'INVALID_JSON']); }
            });
        });
        const timer = setTimeout(() => req.destroy(new Error('timeout')), 8000);
        req.on('close', () => clearTimeout(timer));
        req.on('socket', socket => {
            function ready() {
                connected = true;
                localPort = socket.localPort;
            }
            if (socket.connecting) socket.once('connect', ready);
            else ready();
        });
        req.on('error', e => failure(e, 'request'));
        req.end(post ? '{}' : undefined);
    });
}

async function worker(i) {
    const read = mode === 'read' || (mode === 'mixed' && i % 2 === 1);
    const user = mode === 'split' || mode === 'mixed' ? 1 + i % 2 : 1;
    let cancel = false;
    let id;
    let round = 0;
    do {
        if (!read && id === undefined) id = 2 * next++ + user;
        const path = read ? '/wallet' : '/orders/' + id + (cancel ? '/cancel' : '/pay');
        const index = (i + round++) % ports.length;
        const before = performance.now();
        const [status, code] = await send(ports[index], user, path);
        const elapsed = performance.now() - before;
        const bucket = Math.floor((before - started) / 10000);
        if (!buckets.has(bucket)) buckets.set(bucket, {codes:{}, http:{}, all:[], ok:[], targets:[]});
        const data = buckets.get(bucket);
        data.targets[index] = (data.targets[index] || 0) + 1;
        data.http[status] = (data.http[status] || 0) + 1;
        data.codes[code] = (data.codes[code] || 0) + 1;
        data.all.push(elapsed);
        if (status === '200') {
            data.ok.push(elapsed);
            if (!read) {
                cancel = !cancel;
                if (!cancel) id = undefined;
            }
        } else {
            // Keep the order ID until this operation succeeds. Count every attempt.
            await delay(100);
        }
    } while (performance.now() < deadline);
}
const workers = Array.from({length:clients}, (_, i) => worker(i));
await Promise.all(workers);
const elapsed = (performance.now() - started) / 1000;
agent.destroy();
console.log(JSON.stringify({elapsed, errors, buckets:Object.fromEntries(buckets)}));
