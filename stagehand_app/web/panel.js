// The panel, step by step: a dock in OBS. After pad.js. It shows GET /state and sends what is pressed.
// Which step it is follows from the state, so a reload goes on where it was. Kept here only: a step gone back to, a page opened
// from the working view, and in localStorage "guide-later" (the guide's last step is over or was put off) and "guide-try" (its end is on).
const $ = (q, el) => (el || document).querySelector(q);
const esc = t => String(t ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const KIND = { still: 'Still', animation: 'Animation', live: 'Real move' };
const SEES = { still: 'Viewers see a still picture of the next shot until the camera is there.',
  animation: 'Viewers see a drawing of the camera turning until it is there.', live: 'Viewers see the camera turn.' };
const NAMES = ['Close-up', 'Product', 'Wide'];
const SEND_MS = 50, POLL_MS = 150, ACTIVE = 0.15, OK_MS = 1300, TWICE_MS = 500;
const here = /^(127\.0\.0\.1|localhost)$/.test(location.hostname);      // on the Mac itself, not on a phone
const inOBS = here && /\bOBS\//.test(navigator.userAgent);              // the dock
const SCAN = here ? 'Scan this with your phone' : 'Scan this with the camera phone';
let page = 0;                    // which version of this page it is: another one is loaded when the program has it
let down = false;                // a mouse button or finger is down
let finger = false;              // it is a finger on the part that scrolls
let st = null, fails = 0, pad = false, zooms = [];
let shown = { key: '' }, since = 0;     // the screen that is on, and since when
let back = 0;                    // the guide's step gone back to (0: where the state says)
let face = '';                   // opened from the working view: settings, camera, zone, add; code also from the guide
let pick = '';                   // which camera, further in: choose, stream, device, scan, joining (the phone is there), ask
let focus = 0;                   // which of the three the controller is on
let form = null;                 // the stream / device form: { kind, url, device, zoom, err, busy }
let asking = null;               // the question before a change: { to, from, scenes, stays, body: what was asked for }
let fine = null;                 // "Phone connected" for a moment: { what, until }
let made = '', wantNew = false, moved = null, upT = 0;
const mark = { get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set: (k, on) => { try { if (on) localStorage.setItem(k, '1'); else localStorage.removeItem(k); } catch (e) { /* asked again */ } } };

// ---------- the program ----------
let toastT = 0;
function toast(msg, bad) {
  if (!msg) return;
  const t = $('#toast'); t.textContent = msg; t.className = bad ? 'bad' : ''; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, bad ? 4500 : 2000);
}
async function send(path, body, keep) {
  return (await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body || {}), keepalive: !!keep })).json();
}
async function post(path, body, quiet) {
  try { const j = await send(path, body); if (!quiet || !j.ok) toast(j.msg, !j.ok); poll(); return j; }
  catch (e) { toast('The program did not answer.', true); return { ok: false }; }
}
let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try { const r = await fetch('/state', { signal: AbortSignal.timeout(1000) }); if (r.ok) { st = await r.json(); fails = 0; page = page || st.app.page; if (page !== st.app.page && !down) location.reload(); render(); } else fails++; } catch (e) { fails++; }
  polling = false;
  $('#gone').hidden = fails < 6;
}
setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
if (!here) $('#gone div').innerHTML = '<b>No answer from the Mac</b>Is Stagehand running there, and is this phone on the same Wi-Fi?';
// asked again each time a view that lists them opens: a plugin may have been written meanwhile. The list before shows until then, or if it fails
const loadZooms = async () => { try { const r = await fetch('/zooms'); if (r.ok) { zooms = (await r.json()).zooms; render(); } } catch (e) { /* the next time */ } };
const lenses = () => zooms.filter(z => z.key !== 'phone_in_obs');     // the phone's is no other camera's

// ---------- what the state says ----------
const head = () => st.sides.A.head, headOn = () => head().state === 'on';
const picked = () => st.app.camera_chosen && st.app.camera_chosen.kind ? st.app.camera_chosen : st.app.camera;
const isPhone = () => !!st.app.camera_chosen && st.app.camera_chosen.kind === 'phone';
const phoneThere = () => /^(on|link)$/.test(st.app.phone.state) && !st.app.phone.dark;
const phoneOn = () => st.app.phone.state === 'on' && !st.app.phone.dark;
const what = () => isPhone() ? 'phone' : (picked() || {}).name || 'camera';
const now = () => st.app.scenes.find(s => s.current);
const shots = () => st.app.scenes.filter(s => s.shot);
const q = s => `“${esc(s.name)}”`;
const over = () => !!st.app.camera_chosen && (shots().length > 1 || !!mark.get('guide-later'));    // the guide is behind us
// a step is behind us when it is answered, or when the one after it is: a phone that drops out later does not lead back to it
function stepNow() {
  const a = st.app;
  if (!a.camera_chosen || pick || (isPhone() && !(phoneOn() || (shown.n > 1 && phoneThere())) && !head().unit)) return 1;
  if (!headOn() && !a.zone.answered) return 2;
  if (!a.zone.answered) return 3;
  return shots().length ? 5 : 4;
}

// ---------- drawings ----------
const PHONE = '<rect x="98" y="74" width="44" height="25" rx="3" fill="#161b22" stroke="#e6eaef" stroke-width="2"/><circle cx="134" cy="81" r="2.6" fill="#e6eaef"/>';
const HEAD = '<rect x="113" y="99" width="14" height="6" fill="#4f5966"/><rect x="102" y="105" width="36" height="17" rx="2" fill="#2c343f"/><rect x="98" y="124" width="44" height="13" rx="2" fill="#2c343f"/>';
const art = (h, s) => `<svg class="art" viewBox="0 0 240 ${h}" aria-hidden="true">${s}</svg>`;
const ART = {
  start: () => art(140, `<g fill="#11161d" stroke-width="2"><rect class="shot1" x="12" y="14" width="72" height="42" rx="2" stroke="#2c343f"/><rect class="shot2" x="156" y="14" width="72" height="42" rx="2" stroke="#2c343f"/></g>
    <g fill="#7a8694"><circle cx="38" cy="33" r="4"/><path d="M30 50c0-14 16-14 16 0z"/><circle cx="60" cy="33" r="4"/><path d="M52 50c0-14 16-14 16 0z"/><circle cx="192" cy="31" r="9"/><path d="M174 55c0-22 36-22 36 0z"/></g>
    <rect x="98" y="124" width="44" height="13" rx="2" fill="#2c343f"/><g class="turn"><path d="M120 76 104 44h32z" fill="#f26b21" opacity=".28"/><g transform="translate(0 5)"><rect x="102" y="101" width="36" height="16" rx="2" fill="#2c343f"/>${PHONE}</g></g>`),
  head: () => art(140, `<rect x="0" y="137" width="240" height="2" fill="#2c343f"/><g transform="translate(-24 0)">${PHONE}${HEAD}<circle cx="131" cy="113" r="2.6" fill="#5aa66f"/><circle cx="135" cy="130" r="2.6" fill="#5aa66f"/></g>
    <text x="134" y="91">${isPhone() ? 'Phone, on its side' : 'Your camera'}</text><text x="134" y="117">Both parts on</text>`),
  zone: () => art(118, `<g transform="translate(0 -22)"><path d="M120 104 50 62M120 104 190 62" stroke="#5aa66f" stroke-width="2" stroke-dasharray="4 4"/><path d="M50 62A82 82 0 0 1 190 62z" fill="#5aa66f" opacity=".14"/>${PHONE}${HEAD}
    <path d="M98 131c-34 6-24-20-54-10-16 6-20 14-44 14" fill="none" stroke="#7a8694" stroke-width="2.5"/></g><rect x="222" y="14" width="8" height="104" fill="#2c343f"/><text x="4" y="92">Cable</text><text x="190" y="110">Wall</text>`),
  add: s => art(104, `<rect x="58" y="8" width="124" height="72" rx="2" fill="#11161d" stroke="#f26b21" stroke-width="2" stroke-dasharray="5 4"/><path d="M120 32v24M108 44h24" stroke="#f26b21" stroke-width="3"/><text x="120" y="97" text-anchor="middle">${esc(short(s.name, 26))}</text>`),
  // OBS's own list of scenes, with the one to click
  obs: to => { const all = st.app.scenes, i = Math.max(0, all.findIndex(s => s.uuid === to.uuid)), from = Math.max(0, Math.min(i - 1, all.length - 3)), some = all.slice(from, from + 3);
    return art(34 + some.length * 22, `<rect x="30" y="2" width="180" height="${28 + some.length * 22}" rx="3" fill="#161b22" stroke="#2c343f"/><text x="40" y="17" style="fill:#7a8694">Scenes in OBS</text>${some.map((s, n) =>
      `<rect x="34" y="${25 + n * 22}" width="172" height="20" rx="2" fill="${s.uuid === to.uuid ? '#f26b21' : 'none'}"/><text x="42" y="${39 + n * 22}"${s.uuid === to.uuid ? ' style="fill:#fff"' : ''}>${esc(short(s.name, 22))}</text>${
        s.uuid === to.uuid ? `<path transform="translate(178 ${32 + n * 22})" d="M0 0v17l4-4 3 7 3-1-3-7h6z" fill="#fff" stroke="#0d1117"/>` : ''}`).join('')}`); },
  transition: () => art(56, '<rect x="60" y="8" width="120" height="30" rx="3" fill="#f26b21"/><text x="120" y="27" text-anchor="middle" style="fill:#fff;font-size:12px">Transition</text><path transform="translate(158 28)" d="M0 0v17l4-4 3 7 3-1-3-7h6z" fill="#fff" stroke="#0d1117"/>'),
};
const short = (t, n) => t.length > n ? t.slice(0, n - 1) + '…' : t;
const GEAR = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"><path d="'
  + Array.from({ length: 8 }, (_, i) => [[-17, 7], [-10, 10], [10, 10], [17, 7]].map(([d, r], k) => { const t = (i * 45 + d) * Math.PI / 180; return `${i || k ? 'L' : 'M'}${(12 + r * Math.sin(t)).toFixed(1)} ${(12 - r * Math.cos(t)).toFixed(1)}`; }).join('')).join('') + 'z"/><circle cx="12" cy="12" r="3"/></svg>';
const BACK = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M14.5 5 7.5 12l7 7"/></svg>';

// ---------- the screens: { key, n: the step, title, say, live, body, back, second, main: [label, do, v, off], wait } ----------
const item = (act, v, label, sub, opt = {}) => `<button class="item${opt.focus ? ' focus' : ''}${opt.on ? ' on' : ''}" data-do="${act}" data-v="${esc(v)}"${opt.disabled ? ' disabled' : ''}>${opt.radio ? '<span class="radio"></span>' : ''}<span class="it"><b>${esc(label)}</b>${sub ? `<span class="sub">${esc(sub)}</span>` : ''}</span></button>`;
const miss = (msg, label, act, v, calm) => `<div class="miss${calm ? ' calm' : ''}"><span>${msg}</span>${label ? `<button data-do="${act}" data-v="${v || ''}">${label}</button>` : ''}</div>`;

const KINDS = ['phone', 'stream', 'device'];
const pluginLabel = z => z.simulated ? z.name : z.name.split(' (')[0] + ' plugin';
function cameraScreen(n) {       // step 1, and Settings > Camera
  const a = st.app, chosen = a.camera_chosen, view = pick || (!chosen ? 'choose' : isPhone() && !phoneOn() ? 'scan' : 'have');
  const top = { n, title: chosen ? 'Change the camera' : 'Add a camera', say: 'Where does the picture come from?', back: 'cameraback' };
  if (view === 'choose') return { key: 'choose', ...top, back: chosen ? 'cameraback' : '', main: ['Select', 'input', KINDS[focus]],
    body: `<div class="list">${item('input', 'phone', 'Phone', 'Scan a QR code with the phone on the head.', { focus: focus === 0 })}
      ${item('input', 'stream', 'Stream address', 'A camera that sends its picture over the network.', { focus: focus === 1 })}
      ${item('input', 'device', 'Capture device', 'A camera plugged into this computer.', { focus: focus === 2 })}</div>` };
  if (view === 'stream' || view === 'device') return { key: view, ...top, body: formHTML(), main: [form.busy ? 'Connecting…' : 'Connect', 'connect', '', form.busy] };
  if (view === 'ask') return { key: 'ask', n, title: `Change to ${esc(asking.to)}?`, second: ['Cancel', 'keepcamera'], main: [form && form.busy ? 'Changing…' : 'Change camera', 'change', '', form && form.busy],
    say: `It replaces ${esc(asking.from)} in: ${asking.scenes.map(s => `<b>${esc(s.name)}</b>`).join(', ')}. Your shots stay, but check them afterwards.${
      asking.stays.length ? ` It can't be replaced in: ${asking.stays.map(x => `<b>${esc(x)}</b>`).join(', ')}. There it is inside a group or another scene.` : ''}` };
  if (view === 'joining') return { key: 'joining', n, title: 'Your phone', body: '<div class="yes">✓ Phone connected</div>', wait: 'Connecting…' };
  if (view === 'scan') return { key: 'scan', n, title: SCAN, ...scan(a.phone), back: 'cameraback' };
  return { key: 'have', n, title: isPhone() ? 'Your phone' : 'Your camera', body: `<div class="yes">✓ ${isPhone() ? 'Phone connected' : esc(chosen.name)}</div>`, second: ['Another camera', 'pick', 'choose'], main: ['Continue', 'on'] };
}
function formHTML() {
  const f = form, dis = f.busy ? ' disabled' : '', devs = st.app.devices;
  if (f.kind === 'device' && !devs.some(d => d.id === f.device)) f.device = (devs.find(d => d.id === st.app.device) || devs[0] || {}).id || '';
  const src = f.kind === 'stream'
    ? `<form id="conn"><label class="lab" for="url">Stream URL <span class="muted">(MJPEG over HTTP)</span></label><input type="text" id="url" value="${esc(f.url)}" autocomplete="off" autocapitalize="off" spellcheck="false"${dis}></form>`
    : `<label class="lab">Device</label><div class="list compact">${devs.length ? devs.map(d => item('formdevice', d.id, d.name, '', { radio: true, on: f.device === d.id, disabled: f.busy })).join('')
      : '<p class="muted small">No cameras or capture devices found. Plug one in (USB webcam or HDMI capture dongle), then <button class="link" data-do="look">look again</button>.</p>'}</div>`;
  return `${src}<label class="lab">Zoom control <span class="why">A zoom plugin lets Stagehand zoom your camera. Without one, the zoom stays fixed.</span></label><div class="list compact">
    ${item('formzoom', 'none', 'None', 'the zoom stays where you set it', { radio: true, on: f.zoom === 'none', disabled: f.busy })}
    ${lenses().map(z => item('formzoom', z.key, pluginLabel(z), '', { radio: true, on: f.zoom === z.key, disabled: f.busy })).join('')}</div>${f.err ? `<p class="err">${esc(f.err)}</p>` : ''}`;
}
async function connect(body, agreed) {
  if (sending) return;
  sending = true; form = form || {}; form.err = ''; form.busy = true; render();
  let j;
  try { j = await send('/camera/connect', { ...body, agreed }); } catch (e) { j = { ok: false, msg: 'The program did not answer.' }; }
  sending = form.busy = false;
  if (j.ask) { asking = { ...j.ask, body }; pick = 'ask'; }
  else if (j.ok) { await poll(); pick = face = ''; back = 0; form = asking = null; toast(j.msg, j.left.length); }
  else if (pick === body.kind) { form.err = j.msg; render(); $('main').scrollTop = 1e6; }
  else { toast(j.msg, true); pick = body.kind === 'phone' ? st.app.camera_chosen ? 'choose' : '' : body.kind; asking = null; }
  render();
}
// the phone's code is on the screen, or its question: the program keeps looking for the phone, though another camera is still the one in use
const scanning = () => { if (/^(scan|joining)$/.test(pick) || (pick === 'ask' && asking.body.kind === 'phone')) send('/camera/scan').catch(() => {}); };
setInterval(scanning, 2000);
function scan(p) {
  const say = p.dark ? 'The phone is connected but sends no picture. Close other camera pages and apps on it, then open this one again.'
    : p.no_relay ? 'No internet. It is needed for a moment to find the phone.'
    : p.no_wifi ? 'The phone answered, but not over the Wi-Fi. Put the phone and this Mac on the same Wi-Fi.'
    : p.state === 'gone' ? 'The phone is gone. Unlock it and open its camera page again, or scan this.' : 'Then tap <b>Allow</b>. The phone must be on the same Wi-Fi as this Mac.' + (here ? '' : ' Keep the panel open on the Mac too.');
  return { say, body: '<img class="qr" src="/phone/qr.svg" alt="Code to scan with the phone">', wait: p.state === 'link' ? 'Connecting…' : 'Waiting for the phone…' };
}
function headScreen(n) {
  const h = head(), busy = h.state === 'connecting';
  if (headOn()) return { key: 'head-on', n, title: 'The head', body: '<div class="yes">✓ Head connected</div>', back: 'stepback', second: ['Another head', 'forgethead'], main: ['Continue', 'on'] };
  return { key: 'head', n, title: isPhone() ? 'Put the phone on the head' : 'Switch the head on', say: `${isPhone() ? 'Then switch the head on' : 'The motor under your camera'}: both parts.`,
    body: `${ART.head()}${h.msg && !busy ? `<p class="err">${esc(h.msg)}</p>` : ''}`, back: n ? 'stepback' : '',
    ...(busy ? { wait: 'Looking for the head…' } : { main: [h.msg ? 'Try again' : 'Connect the head', 'join'] }) };
}

// ---------- the safe zone ----------
const EDGES = [['top', 'up to the highest it may point', 'Highest tilt', 1], ['bottom', 'down to the lowest it may point', 'Lowest tilt', 1],
  ['left', 'left as far as it may turn', 'Leftmost pan', 0], ['right', 'right as far as it may turn', 'Rightmost pan', 0]];
const deg = v => (Math.round(v) >= 0 ? '+' : '') + Math.round(v) + '°';
const descZone = z => z ? `tilt ${deg(z.tilt[0])} to ${deg(z.tilt[1])}, pan ${deg(z.pan[0])} to ${deg(z.pan[1])}` : 'none: the head may point anywhere';
function zoneScreen(n) {
  const z = st.app.zone;
  if (!headOn()) return { key: 'zone', n, title: 'Safe zone', body: missing(), back: n ? 'stepback' : 'settings', wait: 'Looking for the head…' };
  if (z.answered) return { key: 'zone', n, title: 'Safe zone', say: z.zone ? `Now ${esc(descZone(z.zone))}.` : 'No limits now: the head may point anywhere.', body: ART.zone(), back: n ? 'stepback' : 'settings',
    second: z.zone ? ['Remove it', 'zone', 'remove'] : null, main: n ? ['Continue', 'on'] : [z.zone ? 'Set it again' : 'Set it up', 'zone', 'go'],
    ...(n ? { second: [z.zone ? 'Set it again' : 'Set it up', 'zone', 'go'] } : {}) };
  return { key: 'zone', n, title: 'Can the head hit anything?', say: 'Keep its cables loose. If a wall is near, set how far it may turn.', body: ART.zone(), back: n ? 'stepback' : 'settings',
    second: ['Set it up', 'zone', 'go'], main: ['No, skip', 'zone', 'skip'] };
}
// the edges so far, the map, where the head points: no buttons, so it stays live while an arrow is held
function zoneLive() {
  const z = st.app.zone, w = st.app.where;
  return `<div class="drive"><ul class="edges">${EDGES.map(([k, , t], i) => `<li class="${z.got[k] !== undefined ? 'got' : i === z.i ? 'now' : ''}"><span>${t}</span><span>${
      z.got[k] !== undefined ? deg(z.got[k]) : i === z.i ? '›' : '…'}</span></li>`).join('')}</ul>${diagram(z.got, w)}</div>
    <p class="mono">${w ? `Head now: tilt ${deg(w.tilt)}, pan ${deg(w.pan)}` : 'Head now: not known yet'}</p>
    ${z.msg ? `<p class="st bad">${esc(z.msg)}</p>` : ''}`;
}
function driveScreen(n) {
  const z = st.app.zone;
  if (z.phase === 'saved') return { key: 'zone-saved', n, title: 'Safe zone saved', live: zoneLive(), main: ['Continue', 'zoneseen'] };
  return { key: 'drive', n, title: 'Safe zone', say: `Drive the head <b>${EDGES[z.i][1]}</b>, then confirm.`, live: zoneLive(), body: aimHTML(headOn()) + hint(),
    second: ['Cancel', 'zone', 'cancel'], main: ['This is the edge', 'zone', 'edge', !headOn() || head().moving] };
}
// pan/tilt diagram: confirmed edges as lines, the finished zone shaded, the current pose as a dot. Pan grows to the LEFT in
// the head's numbers, so the x axis runs the other way. This head counts 0 to 360: all pans are taken on one turn first
function diagram(got, w) {
  const W = 150, Ht = 84, turn = v => (v % 360 + 360) % 360, all = EDGES.every(e => got[e[0]] !== undefined);
  let p = w ? [w.pan, w.tilt] : [got.left || 0, got.top || 0], right = got.right;
  if (got.left !== undefined) {
    if (right !== undefined) right = got.left - turn(got.left - right);
    const mid = right !== undefined ? (got.left + right) / 2 : got.left - 90;      // the way it is driven: to the right of the left edge
    p = [mid + turn(p[0] - mid + 180) - 180, p[1]];
  }
  const pans = [p[0], got.left, right].filter(v => v !== undefined), tilts = [p[1], got.top, got.bottom].filter(v => v !== undefined);
  const t0 = Math.min(p[1] - 40, ...tilts) - 2, t1 = Math.max(p[1] + 40, ...tilts) + 2;
  const pc = (Math.max(...pans) + Math.min(...pans)) / 2, ph = Math.max(90, (Math.max(...pans) - Math.min(...pans)) / 2 + 10);
  const X = v => (pc + ph - v) / (2 * ph) * W, Y = v => Ht - (v - t0) / (t1 - t0) * Ht;
  let s = `<line x1="${X(pc)}" y1="0" x2="${X(pc)}" y2="${Ht}" stroke="#232a33"/><line x1="0" y1="${Y((t0 + t1) / 2)}" x2="${W}" y2="${Y((t0 + t1) / 2)}" stroke="#232a33"/>`;
  if (all) {
    const y0 = Y(Math.max(got.top, got.bottom)), y1 = Y(Math.min(got.top, got.bottom));
    s += `<rect x="${X(got.left)}" y="${y0}" width="${X(right) - X(got.left)}" height="${y1 - y0}" fill="#5aa66f2e" stroke="#5aa66f"/>`;
  } else {
    for (const k of ['top', 'bottom']) if (got[k] !== undefined) s += `<line x1="0" x2="${W}" y1="${Y(got[k])}" y2="${Y(got[k])}" stroke="#5aa66f" stroke-width="2"/>`;
    if (got.left !== undefined) s += `<line y1="0" y2="${Ht}" x1="${X(got.left)}" x2="${X(got.left)}" stroke="#5aa66f" stroke-width="2"/>`;
  }
  if (w) s += `<circle cx="${X(p[0])}" cy="${Y(p[1])}" r="4" fill="#f26b21"/>`;
  return `<svg class="diag" viewBox="0 0 ${W} ${Ht}" preserveAspectRatio="none">${s}</svg>`;
}

const hint = () => `<p class="small muted${pad ? '' : ' keys'}">${pad ? 'Right stick turns it, left stick zooms.' : `Or the arrow keys${lens() ? ', and W and S to zoom' : ''}.`}</p>`;
const lens = () => st.zoom && !(st.zoom.max_x && st.zoom.max_x === st.zoom.min_x);

// ---------- what is missing: one line, with the way to put it right ----------
function missing() {
  const a = st.app, p = a.phone, h = head(), out = [];
  if (a.camera_chosen && !picked()) out.push(miss(`The camera “${esc(a.camera_chosen.name)}” is not in these scenes.`, 'Choose', 'open', 'camera'));
  if (isPhone() && p.dark) out.push(miss('The phone sends no picture. Close other camera pages and apps on it, then open its page again.'));
  else if (isPhone() && p.state === 'link') out.push(miss('Connecting to the phone…', '', '', '', true));
  else if (isPhone() && p.state !== 'on') out.push(miss('The phone is gone. Unlock it and open its camera page again.', 'Show code', 'open', 'code'));
  else if (isPhone() && p.upright) out.push(miss('Turn the phone on its side to fill the picture.', '', '', '', true));
  if (h.state === 'connecting' && !h.msg) out.push(miss('Connecting to the head…', '', '', '', true));
  else if (h.unit && !headOn()) out.push(miss(!h.msg || /found|lost|battery/i.test(h.msg) ? 'The head is gone. Are both parts on? It comes back by itself.' : esc(h.msg), h.state === 'connecting' ? '' : 'Try again', 'join'));
  if (st.zoom && st.zoom.fault && !isPhone()) out.push(miss('The zoom does not answer.', 'Settings', 'open', 'settings'));
  if (a.zone.outside) out.push(miss('The camera stands outside the safe zone. You can only turn it back in.'));
  return out.join('');
}

// ---------- a scene: add the camera, aim, save ----------
function addScreen(s, n, first) {
  return { key: 'add', n, title: `Put the ${esc(what())} in your scene`, say: `${first ? 'A scene is what your viewers see. ' : ''}You are on ${q(s)} in OBS.${first && st.app.scenes.length > 1 ? ' For another one, click it there.' : ''}`,
    body: missing() + ART.add(s), main: [`Add ${esc(what())} to ${q(s)}`, 'add', s.uuid] };
}
function saveOff() { return !headOn() || !st.app.camera || !!st.app.going || (isPhone() && !phoneOn()); }
function aimScreen(s, n, same) {
  const a = st.app;
  return { key: 'aim', n, title: `Aim for ${q(s)}`, say: same ? `The camera still shows ${q(same)}. Turn it to something else.` : 'Press the arrows until the picture in OBS looks right.',
    body: missing() + (a.note ? `<p class="st bad">${esc(a.note)}</p>` : '') + aimHTML(headOn()) + hint(), main: [`Save shot for ${esc(s.name)}`, 'save', s.uuid, saveOff() || !!same] };
}
function makeScreen(n) {
  const have = st.app.scenes.map(s => s.name.toLowerCase()), some = NAMES.filter(x => !have.includes(x.toLowerCase()));
  return { key: 'make', n, title: n ? 'Now a second scene' : 'Another scene', say: 'Every scene has its own shot. What will this one show?',
    body: `<form id="make"><input type="text" id="name" maxlength="60" value="${esc(some[0] || '')}" placeholder="Name" aria-label="Name of the scene" autocomplete="off" spellcheck="false"></form>
      <div class="chips">${some.map(x => `<button data-do="name" data-v="${x}">${x}</button>`).join('')}</div>${missing()}
      ${st.app.scenes.some(s => !s.shot) ? '<p class="small muted">Or click one of your other scenes in OBS.</p>' : ''}`, main: ['Make scene', 'make'] };
}
const showIt = s => [`Show ${q(s)}`, 'scene', s.uuid];
function clickScreen(to, n) {
  return { key: 'click', n, title: `Now change to ${q(to)}`, say: 'Click it in OBS, or press Show. Then you aim the camera for it.', body: ART.obs(to), main: showIt(to) };
}
function firstScreen(n) {        // step 4
  const s = now(), one = shots()[0];
  if (one) return { key: 'first-ok', n, title: 'Your first scene', body: `<div class="yes">✓ ${q(one)} has its shot</div>`, back: 'stepback', main: ['Continue', 'on'] };
  if (!s) return { key: 'none', n, title: 'Your first scene', say: 'Click a scene in OBS.', back: 'stepback' };
  return { ...(s.add ? addScreen(s, n, true) : aimScreen(s, n)), back: 'stepback' };
}
function secondScreen(n) {       // step 5
  const s = now(), others = st.app.scenes.filter(x => !x.shot && x.has_camera && !x.current);
  const v = s && !s.shot ? s.add ? addScreen(s, n) : aimScreen(s, n, shots().find(x => x.at)) : others.length && !wantNew ? clickScreen(others.find(x => x.uuid === made) || others[0], n) : makeScreen(n);
  return { ...v, back: 'stepback', second: { click: ['New scene', 'new'], make: ['Later', 'later'] }[v.key] };
}
function anotherScreen() {       // the working view's "Add another scene": the same screens
  const s = now(), to = st.app.scenes.find(x => x.uuid === made);
  const v = !to ? makeScreen() : s && s.uuid === made ? s.add ? addScreen(s) : aimScreen(s, 0, shots().find(x => x.at)) : clickScreen(to);
  return { ...v, back: 'close' };
}

// the end of the guide: the first scene change, and what viewers see meanwhile
function tryScreen() {
  const a = st.app, air = a.scenes.find(s => s.on_air), s = now();
  if (!moved) moved = { air: air && air.uuid, went: false, there: false };
  if (a.going) moved.went = true;
  if (moved.went && !a.going) moved.there = true;
  const to = a.studio && s && !s.on_air && s.shot ? s : a.scenes.find(x => x.shot && !x.on_air);
  if (a.going) return { key: 'moving', title: 'The camera is moving…', say: SEES[a.cover], body: ART.start(), wait: 'On its way…' };
  if (moved.there) return { key: 'ready', title: a.note ? 'The camera stopped' : 'It’s ready', say: a.note ? esc(a.note) : 'Change scenes, and the camera follows.',
    body: `<h3>While the camera moves, viewers see</h3>${seg()}<p class="small muted">${SEES[a.cover]} Change scenes again to try it.</p>`, main: ['Done', 'tried'] };
  const press = a.studio && to === s;
  return { key: 'try', title: press ? 'Now press Transition in OBS' : `Now change to ${to ? q(to) : 'the other scene'}`,
    say: `${press ? 'Or press Show here.' : `Click it in OBS${a.studio ? ' and press Transition' : ''}, or press Show.`} The camera turns to its shot by itself.`,
    body: missing() + (press ? ART.transition() : to ? ART.obs(to) : ''), second: ['Skip', 'tried'], ...(to ? { main: showIt(to) } : { wait: 'Waiting…' }) };
}

// ---------- the working view ----------
const pic = s => s.shot && s.shot.still ? `<div class="pic"><img src="/still/${esc(s.shot.still)}" alt=""></div>` : '<div class="pic">No shot</div>';
const seg = () => `<div class="seg">${Object.entries(KIND).map(([k, t]) => `<button data-do="cover" data-v="${k}"${st.app.cover === k ? ' class="on"' : ''}>${t}</button>`).join('')}</div>`;
function workScreen() {
  const a = st.app, s = now(), on = headOn();
  const warn = a.warnings.map(w => /Line up/.test(w) ? miss('The head was switched off, so the shots may be off now. Line them up first.', 'Line up', 'lineup') : miss(esc(w))).join('')
    + (on && picked() && !a.zone.answered ? miss(`No safe zone yet for ${esc(what())}.`, 'Choose', 'open', 'zone', true) : '');
  let me = '';
  if (s) {
    const [c, t] = a.going ? ['go', `Camera is moving to ${s.uuid === a.going ? 'this shot' : (a.scenes.find(x => x.uuid === a.going) || {}).name || ''}…`]
      : a.note ? ['bad', a.note] : s.add ? ['', `${isPhone() ? 'The phone' : what()} is not in this scene yet.`] : !s.shot ? ['', 'No shot yet. Aim, then save.']
      : s.outside ? ['bad', 'This shot is outside the safe zone. The camera stays where it is.'] : s.at ? ['ok', 'Camera is at this shot'] : ['', 'Camera is somewhere else'];
    const main = s.add ? [`Add ${esc(what())} to ${q(s)}`, 'add', false] : [`${s.shot ? 'Save new shot for' : 'Save shot for'} ${esc(s.name)}`, 'save', saveOff()];
    me = `<div class="nm">${esc(s.name)}</div><div class="st ${c}">${esc(t)}</div>${aimHTML(on)}
      ${picked() ? `<button id="save"${s.at && !s.add ? '' : ' class="primary"'} data-do="${main[1]}" data-v="${esc(s.uuid)}"${main[2] ? ' disabled' : ''}><span>${main[0]}</span>${pad ? padBadge('confirm') : ''}</button>` : ''}
      <div class="links">${s.shot ? `${!s.at && !a.going && on ? '<button class="link" data-do="go">Go to the saved shot</button>' : ''}<button class="link" data-do="forget" data-v="${esc(s.uuid)}">Remove shot</button>` : ''}</div>`;
  }
  return { key: 'work', body: `${missing()}${warn}${me}<h3 style="margin-top:8px">Scenes: press one to put it on air</h3>${a.scenes.map(x => `<div class="sc${x.current ? ' cur' : ''}">${pic(x)}<div><b><button data-do="scene" data-v="${esc(x.uuid)}">${esc(x.name)}${x.on_air ? '<i>On air</i>' : ''}</button></b>
    ${x.shot ? `<select data-scene="${esc(x.uuid)}" aria-label="What viewers see on the way to ${esc(x.name)}"><option value="">Default (${KIND[a.cover]})</option>
      ${Object.entries(KIND).map(([k, t]) => `<option value="${k}"${x.shot.cover === k ? ' selected' : ''}>${t}</option>`).join('')}</select>` : `<span class="small muted">${x.current ? 'Aim, then save' : 'Choose it to aim'}</span>`}${x.outside ? '<span class="out">Outside the safe zone</span>' : ''}</div></div>`).join('')}
    ${picked() ? '<button class="more" data-do="open" data-v="add">Add another scene</button>' : ''}
    <button class="more" data-do="prompter">Teleprompter</button>${inOBS ? '<div class="links"><button class="link" data-do="prompterout">Teleprompter in my browser</button></div>' : ''}
    <h3>While the camera moves, viewers see</h3>${seg()}` };
}
function settingsScreen() {
  const a = st.app, z = st.zoom, set = (t, sub, ctl) => `<div class="set"><div><b>${t}</b><span>${sub}</span></div>${ctl}</div>`, btn = (label, act, v) => `<button data-do="${act}" data-v="${v || ''}">${label}</button>`;
  const opt = (v, t, on) => `<option value="${esc(v)}"${on ? ' selected' : ''}>${esc(t)}</option>`;
  return { key: 'settings', title: 'Settings', main: ['Done', 'close'], body:
    set('Camera', esc((a.camera_chosen || {}).name || 'None'), btn('Change', 'open', 'camera'))
    + (isPhone() ? '' : set('Zoom', z && z.fault ? '<span class="err">Does not answer</span>' : 'What drives its zoom', `<select data-set="zoom" aria-label="Zoom">${opt('none', 'No zoom', !z)}${lenses().map(x => opt(x.key, x.name, z && z.plugin === x.key)).join('')}</select>`))
    + set('Head', headOn() ? 'Connected' : head().state === 'connecting' ? 'Connecting…' : 'Not found', btn('Another', 'forgethead'))
    + set('Safe zone', a.zone.zone ? esc(descZone(a.zone.zone)) : 'No limits', btn(a.zone.zone ? 'Change' : 'Set up', 'open', 'zone'))
    + set('Line up', 'Head was switched off? Puts all shots right again.', btn('Line up', 'lineup'))
    + (here ? set('Use on my phone', 'This panel on a phone, as a remote', btn('Show', 'open', 'remote')) : '')
    + set('Move speed', `${Math.round(a.move_speed * 100)}%`, `<input type="range" data-slide="move_speed" min="0.1" max="1" step="0.05" value="${a.move_speed}" aria-label="Move speed">`) };
}
function remoteScreen() {
  const u = st.app.address;
  return { key: 'remote', title: 'This panel on your phone', say: u ? 'Scan this, or type the address. The phone must be on the same Wi-Fi as this Mac.' : 'This Mac is not on a network. Connect it to the Wi-Fi first.',
    body: u ? `<img class="qr" src="/panel/qr.svg?${esc(u)}" alt="Code that opens this panel on a phone"><p class="addr">${esc(u)}</p>${isPhone() ? '<p class="small muted">Not with the phone that is your camera: take another one.</p>' : ''}` : '',
    back: 'settings', main: ['Done', 'close'] };
}
function lineScreen() {
  const s = st.app.scenes.find(x => x.uuid === st.app.lining) || now();
  return { key: 'lineup', title: `Line up ${q(s)}`, say: 'Aim until the two pictures are one.', body: `<div class="pic"><img id="cam" alt=""><img class="over" src="/still/${esc((s.shot || {}).still)}" alt=""></div>${aimHTML(headOn())}`,
    second: ['Cancel', 'lineupcancel'], main: ['They match', 'lineupdone', '', !headOn()] };
}
function obsScreen() {
  const a = st.app;
  if (a.obs.needs_password) return { key: 'password', title: 'OBS asks for a password', say: 'In OBS: Tools > WebSocket Server Settings > Show Connect Info. Copy it from there.',
    body: '<form id="pw"><input type="text" id="word" placeholder="Password" aria-label="Password" autocomplete="off" spellcheck="false"></form>', main: ['Connect', 'password'] };
  if (Date.now() - upT < 4000) return { key: 'wait', title: 'Connecting to OBS…' };
  return { key: 'obs', title: 'Let OBS be controlled', say: 'In OBS, open <b>Tools > WebSocket Server Settings</b> and tick <b>Enable WebSocket server</b>.', wait: 'Waiting for OBS…' };
}

// ---------- which screen ----------
function screen() {
  const a = st.app, guide = !over(), n = guide ? 3 : 0;
  if (a.obs.up) upT = 0; else { upT = upT || Date.now(); return obsScreen(); }
  if (!a.scenes.length) return null;                                   // OBS is changing collections, or has only just answered
  if (a.zone.phase === 'drive') { fine = { zone: 1 }; return driveScreen(n); }
  if (a.zone.phase === 'saved' && fine && fine.zone) return driveScreen(n);
  if (a.lining) return lineScreen();
  // it happened by itself: say so for a moment, then go on
  if (shown.key === 'scan' && phoneOn()) fine = { what: 'Phone connected', until: Date.now() + OK_MS, n: shown.n };
  if (shown.key === 'head' && headOn()) fine = { what: 'Head connected', until: Date.now() + OK_MS, n: shown.n };
  if (fine && fine.until > Date.now()) return { key: 'fine', n: fine.n, title: fine.what, body: '<div class="yes big">✓</div>' };
  if (fine && fine.what && pick === 'scan' && !isPhone()) { fine = null; pick = 'joining'; connect({ kind: 'phone' }); }      // only now it takes the other one's place
  if (fine) { if (fine.what) { back = 0; pick = ''; if (/camera|code/.test(face)) face = ''; } fine = null; }
  if (face === 'code') return phoneOn() ? (face = '', screen()) : { key: 'scan', title: SCAN, ...scan(a.phone), back: 'close' };
  if (guide) {
    if (!a.camera_chosen) { mark.set('guide-later'); mark.set('guide-try'); if (!pick) face = ''; }
    const at = stepNow(), n = back && back < at ? back : (back = 0, at);
    return [cameraScreen, headScreen, zoneScreen, firstScreen, secondScreen][n - 1](n);
  }
  back = 0;
  if (!head().unit) return headScreen(0);
  if (shown.n === 5) { mark.set('guide-try', !!shots()[1]); moved = null; wantNew = false; made = ''; }
  if (mark.get('guide-try')) return tryScreen();
  return face === 'settings' ? settingsScreen() : face === 'camera' ? cameraScreen(0) : face === 'zone' ? zoneScreen(0) : face === 'remote' ? remoteScreen() : face === 'add' ? anotherScreen() : workScreen();
}

// ---------- the page ----------
const html = new WeakMap();      // set only what changed: a held button and an open list stay
function put(el, h, live) {      // live: nothing in it to press, so it goes on changing while an arrow is held
  if (html.get(el) === h) return;
  if (!live) {
    const f = document.activeElement;
    if (el.contains(f) && /SELECT|INPUT/.test(f.tagName) && f.type !== 'range' && document.hasFocus()) return;
    if (down || (held && el.contains(held.by))) return;       // a button replaced under the finger would lose its click
  }
  html.set(el, h); el.innerHTML = h;
}
function render() {
  if (!st) return;
  const hold = here && (isPhone() || st.app.phone_scan) && !st.app.phone_in_obs, f = $('#hold');
  if (hold !== !!f.firstChild) f.innerHTML = hold ? '<iframe src="/phone?wait" title="The phone, until it is in OBS"></iframe>' : '';
  put($('#stop'), `Stop${pad ? padBadge('back') : '<kbd>Esc</kbd>'}`);
  if (down) { if (st.app.zone.phase === 'drive' && shown.key === 'drive') put($('#live'), zoneLive(), true); return; }    // the rest when it is let go: never half a new screen
  const v = screen() || (shown.key ? null : { key: 'wait', title: 'Connecting to OBS…' });
  if (!v) return;
  const id = v.key + (v.n || '') + (/^(aim|add|click)$/.test(v.key) ? v.title : '');
  if (id !== shown.id) {
    if (document.activeElement !== document.body) document.activeElement.blur();     // what was being typed belongs to the screen before
    since = performance.now(); $('main').scrollTop = 0; html.delete($('#body'));
    if (/^(stream|device|settings)$/.test(v.key)) loadZooms();
  }
  shown = { id, key: v.key, n: v.n };
  const btn = (b, cls, more) => b ? `<button class="${cls}" data-do="${b[1]}" data-v="${esc(b[2] || '')}"${b[3] ? ' disabled' : ''}${more || ''}><span>${b[0]}</span>${cls.startsWith('main') && pad ? padBadge('confirm') : ''}</button>` : '';
  put($('#gear'), v.key === 'work' ? `<button data-do="open" data-v="settings" title="Settings" aria-label="Settings">${GEAR}</button>` : '');
  put($('#top'), (v.n ? `<div class="count">${[1, 2, 3, 4, 5].map(i => `<i class="${i < v.n ? 'got' : i === v.n ? 'now' : ''}"></i>`).join('')}<span>Step ${v.n} of 5</span></div>` : '')
    + (v.title ? `<h2>${v.title}</h2>` : '') + (v.say ? `<p class="say">${v.say}</p>` : ''), true);
  put($('#live'), v.live || '', true);
  put($('#body'), v.body || '');
  put($('#foot'), (v.back ? `<button class="backarrow" data-do="${v.back}" title="Back" aria-label="Back">${BACK}</button>` : '') + btn(v.second, 'second')
    + (v.main ? btn(v.main, 'main primary', ' id="save"') : v.wait ? `<div class="wait">${v.wait}</div>` : ''));
}
setInterval(() => { const i = $('#cam'); if (i && (i.complete || !i.src)) i.src = '/live.jpg?' + Date.now(); }, 200);

function aimHTML(on) {
  const d = on ? '' : ' disabled', x = st.zoom && st.zoom.x;
  return `<div class="aim"><div class="cross"><button data-y="1" aria-label="Up"${d}>▲</button><button data-x="-1" aria-label="Left"${d}>◀</button>
    <button data-x="1" aria-label="Right"${d}>▶</button><button data-y="-1" aria-label="Down"${d}>▼</button></div>
    ${lens() ? `<div class="lens"><button data-z="1" aria-label="Zoom in">+</button><span>${x ? x.toFixed(1) + '×' : '–'}</span><button data-z="-1" aria-label="Zoom out">−</button></div>` : ''}</div>`;
}
// OBS does not always hand a dock the letting go of the mouse: buttons act when pressed ("click" is for the keyboard and
// the controller), and a mouse that moves with no button down has let go
// After a right-click in OBS (its Duplicate menu) the page may go on thinking that button is down: the left one then gives
// only mouse events, no pointer events, and every button here, Stop too, would be dead. They are made up for it
for (const [mouse, pointer] of [['mousedown', 'pointerdown'], ['mouseup', 'pointerup']])
  document.addEventListener(mouse, e => { if (!e.button && e.buttons & ~1) e.target.dispatchEvent(new PointerEvent(pointer, { bubbles: true, cancelable: true, buttons: e.buttons })); }, true);
// A finger may be about to scroll: in the part that scrolls it counts when it was a tap
document.addEventListener('pointerdown', e => { finger = e.pointerType === 'touch' && !!e.target.closest('main'); if (!e.button && !finger) act(e); });
document.addEventListener('click', e => { if (!e.detail || finger) act(e); });
let armed = null;                // pressed once, asked again: no dialog in a dock
function twice(b, fn) {
  if (armed && armed.b === b) { clearTimeout(armed.t); armed = null; fn(); return; }
  const was = b.innerHTML; b.textContent = 'Sure?';
  armed = { b, t: setTimeout(() => { armed = null; b.innerHTML = was; }, 3000) };
}
let sending = false;             // one press at a time
async function once(path, body, quiet) {
  if (sending) return { ok: false };
  sending = true;
  try { return await post(path, body, quiet); } finally { sending = false; }
}
const DO = {
  on: () => { back = back ? back + 1 : 0; face = ''; }, stepback: () => { back = shown.n - 1; },
  pick: v => { pick = v; },
  cameraback: () => {
    if (pick === 'choose') { pick = ''; if (face === 'camera') face = 'settings'; }
    else { pick = 'choose'; form = null; }
  },
  input: async v => {
    focus = KINDS.indexOf(v);
    if (v === 'phone') {
      if (!st.app.camera_chosen || phoneOn()) return connect({ kind: 'phone' });
      pick = 'scan'; return scanning();
    }
    if (st.sim && !zooms.length) await loadZooms();
    const sim = zooms.find(z => z.simulated), other = isPhone() || !st.app.camera_chosen;     // --sim: its zoom, unless this camera was given none
    form = { kind: v, url: '', device: st.app.device, zoom: st.zoom && !isPhone() ? st.zoom.plugin : sim && other ? sim.key : 'none' };
    if (v === 'stream') try { form.url = (await (await fetch('/camera/stream')).json()).url; } catch (e) { /* typed then */ }
    else once('/camera/look', {}, true);
    pick = v;
  },
  look: () => once('/camera/look', {}, true), formdevice: v => { form.device = v; form.err = ''; }, formzoom: v => { form.zoom = v; },
  connect: () => { if ($('#url')) { form.url = $('#url').value; $('#url').blur(); } return connect({ kind: form.kind, url: form.url, device: form.device, zoom: form.zoom }); },
  change: () => connect(asking.body, asking.scenes.map(s => s.uuid)),
  keepcamera: () => { asking = form = null; pick = ''; if (face === 'camera') face = 'settings'; },
  join: () => once('/head', { head: 'A', mac: 'join' }, true),
  forgethead: (v, b) => twice(b, () => { face = ''; back = 0; once('/forget', { head: 'A' }, true); }),
  zone: async v => { if (v === 'go') back = 0; const j = await once('/zone', { do: v }, v === 'skip'); if (j.ok && v !== 'edge' && v !== 'go') { back = 0; if (face === 'zone') face = shown.key === 'drive' || v === 'remove' ? 'settings' : ''; } },
  zoneseen: () => { fine = null; if (face === 'zone') face = 'settings'; },
  add: v => once('/camera/add', { scene: v }),
  save: async v => { const j = await once('/shot/save', { scene: v }); if (j.ok && face === 'add') { await poll(); face = made = ''; } },
  name: v => { $('#name').value = v; },
  make: async () => {
    const j = await once('/scene/new', { name: $('#name').value }, true);
    if (j.ok) { made = j.scene; wantNew = false; await poll(); if (!j.chosen) toast('You are live, so nothing was changed for your viewers.'); }
  },
  new: () => { wantNew = true; }, later: () => { mark.set('guide-later', true); shown.n = 0; }, tried: () => { mark.set('guide-later', true); mark.set('guide-try'); },
  open: v => { face = v; made = ''; pick = v === 'camera' ? 'choose' : ''; },
  settings: () => { face = 'settings'; }, close: () => { face = made = pick = ''; },
  prompter: () => { location.href = '/teleprompter'; }, prompterout: () => post('/teleprompter/browser'),
  tutorial: () => post('/tutorial'),
  scene: v => post('/scene/show', { scene: v }, true),
  go: () => post('/shot/go'), forget: (v, b) => twice(b, () => post('/shot/forget', { scene: v })), cover: v => post('/set', { cover: v }),
  lineup: async () => { if ((await once('/lineup', { do: 'start' })).ok) face = ''; }, lineupdone: () => once('/lineup', { do: 'done' }), lineupcancel: () => once('/lineup', { do: 'cancel' }),
  password: () => { post('/obs/password', { password: $('#word').value }); document.activeElement.blur(); },
};
if (inOBS) {                     // a link in a dock opens a bare window of OBS's own: the Mac opens this one, when pressed
  const a = $('#tutorial a');
  a.dataset.do = 'tutorial'; a.onclick = e => e.preventDefault();
}
async function act(e) {
  const b = e.target.closest('[data-do]'); if (!b || b.disabled || !st) return;
  if (b.closest('#foot') && performance.now() - since < TWICE_MS) return;        // a double click must not press the next screen's button too
  await DO[b.dataset.do](b.dataset.v, b);
  render();
}
document.addEventListener('change', e => {
  const t = e.target, d = t.dataset; if (!st) return;
  if (t.tagName === 'SELECT') t.blur();
  if (d.set === 'zoom') post('/zoom', { key: t.value === 'none' ? null : t.value }, true);
  else if (d.scene) post('/set', { scene: d.scene, scene_cover: t.value });
  else if (d.slide) post('/set', { [d.slide]: +t.value });
});
document.addEventListener('input', e => { if (e.target.id === 'url' && form) form.url = e.target.value; });
document.addEventListener('submit', async e => { e.preventDefault(); await DO[{ pw: 'password', conn: 'connect' }[e.target.id] || 'make'](); render(); });
$('#stop').onpointerdown = stop;                               // at once, not when let go
$('#stop').onclick = e => { if (!e.detail) stop(); };          // by the keyboard
document.addEventListener('pointerdown', () => { down = true; }, true);
for (const n of ['pointerup', 'pointercancel']) document.addEventListener(n, () => setTimeout(() => { down = false; }), true);
document.addEventListener('pointermove', e => { if (down && !(e.buttons & 1)) { down = false; release(); } }, true);
function stop() { release(); return post('/stop'); }

// ---------- aiming: held buttons, held keys, the controller (right stick turns, left stick up / down zooms) ----------
let held = null, sent = 0, zeros = 3, busy = false, was = {};
const keys = {};
const KEY = { ArrowLeft: { x: -1 }, ArrowRight: { x: 1 }, ArrowUp: { y: 1 }, ArrowDown: { y: -1 }, '+': { z: 1 }, '=': { z: 1 }, '-': { z: -1 } };
const ZOOM_KEY = { KeyW: { z: 1 }, KeyS: { z: -1 } };   // held, by the key's place on the keyboard; the last pressed wins
function release() { if (held) held.by.classList.remove('held'); held = null; for (const k in keys) delete keys[k]; }
function stick(body, keep) {
  if (busy && !keep) return;
  busy = true;
  send('/stick', { head: 'A', ...body }, keep).then(j => { if (!j.ok && j.msg) toast(j.msg, true); if (j.stopped) release(); }).catch(() => {}).finally(() => { busy = false; });
}
function letGo() { release(); if (zeros < 3) stick({}, true); zeros = 3; }
document.addEventListener('pointerdown', e => {
  const b = e.target.closest('[data-x],[data-y],[data-z]'); if (!b || b.disabled) return;
  e.preventDefault(); if (e.isTrusted) b.setPointerCapture(e.pointerId); b.classList.add('held');
  held = { by: b, x: +b.dataset.x || 0, y: +b.dataset.y || 0, z: +b.dataset.z || 0 };
});
for (const n of ['pointerup', 'pointercancel']) document.addEventListener(n, release);
function loop() {
  const p = pickPad(), now = performance.now(), kind = p ? padKindOf(p) : padKind;
  if (!!p !== pad || kind !== padKind) { if (pad && !p) { letGo(); was = {}; toast('Controller disconnected', true); } pad = !!p; padKind = kind; render(); }
  const m = { x: 0, y: 0, key: 0, key_y: 0, zoom: 0 };
  if (p) {
    for (const [name, i] of [['save', 0], ['stop', 1]]) {
      const on = pressed(p, i);
      if (on && !was[name]) { if (name === 'stop') stop(); else { const b = $('#save'); if (b && !b.disabled) b.click(); } }
      was[name] = on;
    }
    for (const [name, i, by] of [['up', 12, 2], ['down', 13, 1]]) {      // the d-pad, among the three cameras
      const on = pressed(p, i);
      if (on && !was[name] && shown.key === 'choose') { focus = (focus + by) % 3; render(); }
      was[name] = on;
    }
    const f = v => Math.abs(v || 0) > ACTIVE ? v : 0;
    m.x = f(p.axes[2]); m.y = f(p.axes[3]); m.zoom = Math.abs(p.axes[1]) > 0.3 ? -p.axes[1] : 0;
  }
  for (const h of [held, ...Object.values(keys)]) if (h) { m.key += h.x || 0; m.key_y += h.y || 0; if (h.z) m.zoom = h.z * 0.5; }
  const any = Object.values(m).some(v => v);
  if ((any || zeros < 3) && now - sent >= SEND_MS) { sent = now; zeros = any ? 0 : zeros + 1; stick(m, !any); }
  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);
addEventListener('keydown', e => {
  if (e.key === 'Escape') { stop(); return; }
  const k = ZOOM_KEY[e.code] || KEY[e.key];
  if (e.metaKey || e.ctrlKey || e.altKey || /^(INPUT|SELECT)$/.test(e.target.tagName) || !k) return;
  e.preventDefault(); if (!e.repeat) keys[e.code] = k;       // held on after Stop: it counts no more
});
addEventListener('keyup', e => { delete keys[e.code]; });
addEventListener('blur', () => { down = false; letGo(); }); addEventListener('pagehide', letGo);
document.addEventListener('visibilitychange', () => { if (document.hidden) letGo(); });
document.addEventListener('contextmenu', e => e.preventDefault());
poll();
