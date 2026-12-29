// The real iPad Screen window against a stand-in iPad.
// node tests/screen.test.mjs <python.exe> <EMPTY scratch folder, wiped!>      needs ffmpeg
import { spawn, spawnSync, execFileSync } from 'child_process'; import fs from 'fs'; import path from 'path'; import puppeteer from 'puppeteer-core';
const [, , PY, DIR] = process.argv, here = import.meta.dirname, PORT = 9391;
const sl = ms => new Promise(r => setTimeout(r, ms)); let fail = 0;
const ok = (n, c, x = '') => { console.log(c ? 'PASS' : 'FAIL', n, c ? '' : x); if (!c) fail++; };
fs.rmSync(DIR, { recursive: true, force: true }); fs.mkdirSync(DIR);
const clip = path.join(DIR, 'clip.h264'), LOG = path.join(DIR, 'told.txt');
// Corners as seen at 270 degrees: red top left, green top right, blue bottom left, yellow bottom right. A white bar moves.
const box = (c, x, y) => `drawbox=x=${x}:y=${y}:w=300:h=300:color=${c}:t=fill`;
execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'color=0x404040:s=1536x2048:r=60:d=3', '-f', 'lavfi', '-i', 'color=white:s=100x400:r=60:d=3',
    '-filter_complex', `[0]${box('red', 1236, 0)},${box('0x00ff00', 1236, 1748)},${box('blue', 0, 0)},${box('yellow', 0, 1748)}[a];[a][1]overlay=x=700:y=400+400*t:shortest=1`,
    '-c:v', 'libx264', '-preset', 'ultrafast', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-x264-params', 'aud=1:keyint=9999:slices=1', clip]);
fs.writeFileSync(path.join(DIR, 'settings.json'), JSON.stringify({ clipboard: false, command: [PY, path.join(here, 'fake_ipad.py'), LOG, clip] }));
const env = { ...process.env, IPAD_CONTROL_DATA: DIR, IPAD_CONTROL_COPY: ' test', IPAD_SCREEN_DEBUG_PORT: PORT };
const app = spawn(PY, [path.join(here, '../remote/screen.py')], { env, stdio: 'inherit' });
const told = () => fs.existsSync(LOG) ? fs.readFileSync(LOG, 'utf8').trim().split('\n').map(l => l.slice(l.indexOf(' ') + 1).replace(/^@[\d.]+ /, '')) : [];     // without the times
let mark = 0; const since = () => told().slice(mark), clear = () => { mark = told().length; };
let b, p;
try {
    for (let i = 0; i < 60 && !p; i++) { try { b ??= await puppeteer.connect({ browserURL: `http://127.0.0.1:${PORT}`, defaultViewport: null }); p = (await b.pages()).find(x => /127\.0\.0\.1/.test(x.url())); } catch { } await sl(200); }
    p.on('pageerror', e => ok('page error', false, e.message));
    await p.waitForFunction(() => window.stats?.drawn > 20, { timeout: 8000 });
    await p.bringToFront(); await p.evaluate(() => { stats.frames = stats.drawn = 0; }); await sl(2000);
    const s = await p.evaluate(() => stats);
    ok('plays about 60 frames a second', s.drawn > 95 && s.errors === 0, JSON.stringify(s)); console.log('     ', s.drawn / 2, 'a second');
    ok('decodes without holding frames back', s.frames - s.drawn < 3, JSON.stringify(s));
    const r = await p.evaluate(() => { const q = document.querySelector('canvas').getBoundingClientRect(); return [q.left, q.top, q.width, q.height]; });
    ok('landscape 4:3', Math.abs(r[2] / r[3] - 4 / 3) < .01, r);
    const colours = await p.evaluate(() => { const x = document.querySelector('canvas').getContext('2d'); return [[1400, 100], [1400, 1900], [100, 100], [100, 1900]].map(([a, b]) => [...x.getImageData(a, b, 1, 1).data].slice(0, 3).map(v => +(v > 128)).join('')); });
    ok('colours in the right corners', colours.join() === '100,010,001,110', colours);
    await p.screenshot({ path: path.join(DIR, 'screen.png') });
    const at = (x, y) => [r[0] + r[2] * x, r[1] + r[3] * y];
    // Upright pixels for a place in the landscape picture: x = down from the top, turned round; y = across.
    const near = (l, x, y, d) => { const w = l?.split(' ') ?? []; return w[0] === 't' && Math.abs(w[1] - 1536 * (1 - y)) < 6 && Math.abs(w[2] - 2048 * x) < 6 && w[3] === d; };
    for (const [x, y] of [[.1, .1], [.9, .2], [.3, .9]]) { clear(); await p.mouse.click(...at(x, y)); await sl(120); const t = since().filter(l => l[0] === 't'); ok(`tap ${x},${y}`, t.length === 2 && near(t[0], x, y, '1') && near(t[1], x, y, '0'), t); }
    clear(); await p.mouse.move(...at(.2, .5)); await p.mouse.down(); await p.mouse.move(...at(.8, .5), { steps: 10 }); await p.mouse.up(); await sl(120);
    { const t = since(); ok('drag', near(t[0], .2, .5, '1') && t.length > 5 && near(t.at(-1), .8, .5, '0') && t.slice(0, -1).every(l => l.endsWith(' 1')), t); }
    clear(); await p.mouse.move(...at(.5, .5)); await p.mouse.wheel({ deltaY: 100 }); await p.mouse.wheel({ deltaY: 100 }); await sl(120);
    ok('wheel', near(since()[0], .5, .5, '0') && since().slice(1).join() === 'w 0.0 -120.0,w 0.0 -120.0', since());
    clear(); await p.mouse.click(...at(.6, .4), { button: 'right' }); await sl(500);
    { const t = since(); ok('right = Back, then a swipe if there is no arrow', near(t[0], .6, .4, '0') && t[1] === 'back' && near(t[2], .001, .4, '1') && near(t.at(-1), .56, .4, '0'), t); }
    clear(); await p.mouse.click(...at(.5, .5), { button: 'middle' }); await sl(120); ok('middle = Home', since().join() === 'home 1,home 0', since());
    clear(); await p.click('#apps'); await sl(500); ok('app switcher', since().join() === 'home 1,home 0,home 1,home 0', since());
    clear(); await p.keyboard.down('Shift'); await p.keyboard.press('KeyA'); await p.keyboard.up('Shift'); await p.keyboard.down('Control'); await p.keyboard.press('KeyR'); await p.keyboard.up('Control'); await sl(150);
    ok('typing, and Ctrl as Cmd without reloading', since().join() === 'k 225 1,c 4 65,k 4 0,k 225 0,k 227 1,k 21 1,k 21 0,k 227 0', since());
    clear(); await p.evaluate(() => {
        window.dispatchEvent(new KeyboardEvent('keydown', { code: 'Digit3', key: '£', shiftKey: true, bubbles: true, cancelable: true }));
        window.dispatchEvent(new KeyboardEvent('keyup', { code: 'Digit3', key: '£', shiftKey: true, bubbles: true, cancelable: true }));
    }); await sl(120);
    ok('sends the typed character for any keyboard layout', since().join() === 'c 32 163,k 32 0', since());
    clear(); await p.keyboard.down('KeyB'); await p.evaluate(() => window.dispatchEvent(new Event('blur'))); await sl(150);
    ok('leaving the window lets go of keys', since().includes('k 5 0') && since().includes('release'), since()); await p.keyboard.up('KeyB');
    for (const want of [0, 90, 180]) {
        await p.keyboard.press('F12'); await sl(150); clear();
        const q = await p.evaluate(() => { const c = document.querySelector('canvas'), r = c.getBoundingClientRect(); return [r.left, r.top, r.width, r.height, c.style.transform]; });
        await p.mouse.click(q[0] + q[2] * .2, q[1] + q[3] * .1); await sl(120);
        const e = { 0: [.2, .1], 90: [.1, .8], 180: [.8, .9] }[want], w = since()[0].split(' ');
        ok(`turned to ${want}: picture and taps`, q[4].includes(`rotate(${want}deg)`) && Math.abs(w[1] / 1536 - e[0]) < .01 && Math.abs(w[2] / 2048 - e[1]) < .01, [q[4], since()[0]]);
    }
    // The iPad encoder's own headers (both without and with colour info), checked by ffmpeg after our addition.
    ok('asks for 1152x1536 video', told().includes('video 1152 1536 5000'), told().slice(0, 4));
    clear(); await p.select('#mode', '1536 2048 10000 0'); await sl(100);
    await p.select('#mode', '1536 2048 12000 2'); await sl(100);
    await p.select('#mode', '1344 1792 5000 3'); await sl(100);
    await p.select('#mode', '1152 1536 5000 0'); await sl(100);
    ok('switches capture modes live', since().join() === 'video 1536 2048 10000,video 1536 2048 12000 2,video 1344 1792 5000 3,video 1152 1536 5000', since());
    const sps = await p.evaluate(() => [...framesInOrder(new Uint8Array([0, 0, 0, 1, 0x67, 0x42, 0, 0x33, 0xab, 0x40, 0x30, 0, 0x80, 0xc8, 0, 0, 0, 1, 0x28, 0xce, 0x0d, 0xc3]))]);
    fs.writeFileSync(path.join(DIR, 'sps.h264'), Buffer.from([...sps, 0, 0, 0, 1, 0x65, 0x88]));
    const said = spawnSync('ffmpeg', ['-v', 'trace', '-f', 'h264', '-i', path.join(DIR, 'sps.h264'), '-c', 'copy', '-bsf:v', 'trace_headers', '-f', 'null', '-'], { encoding: 'utf8' }).stderr;
    const field = (txt, n) => txt.match(new RegExp(n + '\\s+\\S+ = (\\d+)'))?.[1];
    ok('stream header says frames are in order', [field(said, 'bitstream_restriction_flag'), field(said, 'max_num_reorder_frames'), field(said, 'max_dec_frame_buffering'), field(said, 'pic_width_in_mbs_minus1'), field(said, 'pic_height_in_map_units_minus1')].join() === '1,0,1,95,127',
        said.split('\n').filter(l => /sps|vui|reorder|buffering|width_in|height_in|restriction|rror/.test(l)).slice(-12).join('\n'));
    const spsVui = await p.evaluate(() => [...framesInOrder(new Uint8Array([0, 0, 0, 1, 0x67, 0x42, 0, 0x32, 0xab, 0x40, 0x2a, 0x01, 0xc3, 0x4d, 0xc0, 0x80, 0x80, 0x80, 0x80, 0, 0, 0, 1, 0x28, 0xce, 0x0d, 0xc3]))]);
    fs.writeFileSync(path.join(DIR, 'sps_vui.h264'), Buffer.from([...spsVui, 0, 0, 0, 1, 0x65, 0x88]));
    const saidVui = spawnSync('ffmpeg', ['-v', 'trace', '-f', 'h264', '-i', path.join(DIR, 'sps_vui.h264'), '-c', 'copy', '-bsf:v', 'trace_headers', '-f', 'null', '-'], { encoding: 'utf8' }).stderr;
    ok('stream header keeps colour info and marks 1344x1792 frames in order', [field(saidVui, 'video_full_range_flag'), field(saidVui, 'bitstream_restriction_flag'), field(saidVui, 'max_num_reorder_frames'), field(saidVui, 'pic_width_in_mbs_minus1'), field(saidVui, 'pic_height_in_map_units_minus1')].join() === '1,1,0,83,111',
        saidVui.split('\n').filter(l => /sps|vui|full_range|reorder|buffering|width_in|height_in|restriction|rror/.test(l)).slice(-12).join('\n'));
    const base = p.url(), origin = new URL(base).origin, code = async (u, h) => (await fetch(u, { headers: h })).status;
    ok('other pages are refused', await code(origin + '/') === 404 && await code(origin + '/x/ipad') === 404 && await code(base + 'ipad', { origin: 'http://evil.test' }) === 404);
    const second = spawn(PY, [path.join(here, '../remote/screen.py')], { env });
    ok('a second start uses the same window', await Promise.race([new Promise(r => second.once('exit', c => r(c === 0))), sl(5000).then(() => second.kill() && false)]));
    clear(); await p.keyboard.press('F10'); await sl(700);
    ok('says when the connection ends', /ended/.test(await p.$eval('#status', e => e.textContent)), await p.$eval('#status', e => e.textContent));
    await p.waitForFunction(() => document.getElementById('status').textContent === '', { timeout: 6000 }); await p.evaluate(() => { stats.drawn = 0; }); await sl(500);
    ok('comes back by itself', await p.evaluate(() => stats.drawn > 15));
    await p.keyboard.press('F9'); await p.waitForFunction(() => /stopped answering/.test(document.getElementById('status').textContent), { timeout: 8000 }).then(() => ok('notices a silent iPad', true), () => ok('notices a silent iPad', false));
} catch (e) { ok('test ran to the end', false, e.stack); }
finally { b?.disconnect(); app.kill(); await sl(500); }
await sl(1000); ok('the iPad side ends with the window', told().at(-1) === 'ended', told().at(-1));
const log = path.join(DIR, 'control.log'); if (fs.existsSync(log)) console.log(fs.readFileSync(log, 'utf8'));
console.log(fail ? `${fail} FAILED` : 'ALL PASSED'); process.exit(fail ? 1 : 0);
