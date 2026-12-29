// Drive the real iPad Screen window and iPad.   node tests/screen_real.mjs <python.exe> <scratch folder> step...
// Never tap in the same run after scrolling: look first. Steps, places as fractions of the picture: tap,x,y  right,x,y  scroll,x,y,seconds (measures speed)  type,text  press,Code
// wheel,x,y,clicks  shift,Code  btn,id  wait,ms  shot,name.   The clipboard is off, so nothing the owner copied is sent.
import { spawn } from 'child_process'; import fs from 'fs'; import path from 'path'; import puppeteer from 'puppeteer-core';
const [, , PY, DIR, ...steps] = process.argv, PORT = 9392, sl = ms => new Promise(r => setTimeout(r, ms));
fs.mkdirSync(DIR, { recursive: true }); fs.writeFileSync(path.join(DIR, 'settings.json'), '{"clipboard": false}');
const app = spawn(PY, [path.join(import.meta.dirname, '../remote/screen.py')], { stdio: 'inherit',
    env: { ...process.env, IPAD_CONTROL_DATA: DIR, IPAD_CONTROL_COPY: ' real test', IPAD_SCREEN_DEBUG_PORT: PORT } });
let b, p;
try {
    for (let i = 0; i < 60 && !p; i++) { try { b ??= await puppeteer.connect({ browserURL: `http://127.0.0.1:${PORT}`, defaultViewport: null }); p = (await b.pages()).find(x => /127\.0\.0\.1/.test(x.url())); } catch { } await sl(200); }
    p.on('pageerror', e => console.log('PAGE ERROR', e.message));
    p.on('console', m => console.log('PAGE', m.text()));
    await p.waitForFunction(() => window.stats?.drawn > 0, { timeout: 12000 }); await p.bringToFront(); await sl(700);
    const at = async (x, y) => { const r = await p.evaluate(() => { const q = document.querySelector('canvas').getBoundingClientRect(); return [q.left, q.top, q.width, q.height]; }); return [r[0] + r[2] * x, r[1] + r[3] * y]; };
    for (const s of steps) {
        const [k, x, y, z] = s.split(',');
        if (k === 'tap') { await p.mouse.click(...await at(+x, +y), { delay: 70 }); await sl(1200); }
        if (k === 'right') { await p.mouse.click(...await at(+x, +y), { button: 'right' }); await sl(1200); }
        if (k === 'scroll') {
            // The wheel is turned inside the page, 60 times a second: from out here it would be too slow to be a fair test.
            const [cx, cy] = await at(+x, +y);
            console.log('scrolling:', await p.evaluate((cx, cy, secs) => new Promise(done => {
                const t0 = performance.now(), stage = document.getElementById('stage'); let sent = 0; stats.drawn = 0;
                const iv = setInterval(() => {
                    const t = (performance.now() - t0) / 1000;
                    if (t > secs) { clearInterval(iv); done(`${(stats.drawn / t).toFixed(1)} frames a second drawn, wheel turned ${(sent / t).toFixed(0)} times a second`); return; }
                    sent++; stage.dispatchEvent(new WheelEvent('wheel', { deltaY: 50 * Math.sin(t * 2.1), clientX: cx, clientY: cy, bubbles: true, cancelable: true }));
                }, 16);
            }), cx, cy, +z));
        }
        if (k === 'flick') {     // flick,x1,y,x2,milliseconds with the real mouse path
            const ms = +s.split(',')[4], A = await at(+x, +y), B = await at(+z, +y); await p.mouse.move(...A); await p.mouse.down(); const t0 = Date.now();
            for (let t = 0; t < 1;) { t = Math.min(1, (Date.now() - t0) / ms); await p.mouse.move(A[0] + (B[0] - A[0]) * t, A[1]); await sl(4); }
            await p.mouse.up(); console.log(s, 'took', Date.now() - t0, 'ms'); await sl(1300);
        }
        if (k === 'wheel') { await p.mouse.move(...await at(+x, +y)); for (let i = 0; i < Math.abs(+z); i++) { await p.mouse.wheel({ deltaY: 100 * Math.sign(+z) }); await sl(40); } await sl(1200); }
        if (k === 'type') await p.keyboard.type(x, { delay: 60 });
        if (k === 'press') await p.keyboard.press(x);
        if (k === 'shift') { await p.keyboard.down('ShiftRight'); await p.keyboard.press(x); await p.keyboard.up('ShiftRight'); }
        if (k === 'btn') { await p.click('#' + x); await sl(1200); }
        if (k === 'wait') await sl(+x);
        if (k === 'shot') await p.screenshot({ path: path.join(DIR, x + '.png') });
    }
    console.log(JSON.stringify(await p.evaluate(() => ({ ...stats, status: document.getElementById('status').textContent }))));
} catch (e) { console.log(e.message, await p?.evaluate(() => ({ ...stats, status: document.getElementById('status').textContent, hidden: document.hidden }))); }
finally { b?.disconnect(); app.kill(); await sl(300); }
const log = path.join(DIR, 'control.log'); if (fs.existsSync(log)) console.log(fs.readFileSync(log, 'utf8'));
process.exit();
