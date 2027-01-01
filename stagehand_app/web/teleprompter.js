// The teleprompter: shows GET /teleprompter/state, the same on every device, and sends what is pressed (prompter.py). Kept
// here only: the text size, and how full the words are.
const $ = q => document.querySelector(q);
const esc = t => String(t ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const POLL_MS = 200, LIST_MS = 2000, SOON_S = 5, CALM_MS = 600, CALM_END_MS = 1000, SIZES = [0.6, 0.7, 0.85, 1, 1.2, 1.4, 1.7, 2];
const here = /^(127\.0\.0\.1|localhost)$/.test(location.hostname);     // on the Mac itself
const inOBS = /\bOBS\//.test(navigator.userAgent);
const keep = { get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* for this time only */ } } };
let st = null, list = null, fails = 0, awake = null, showQR = false, shown = '', auto = false, peek = 0;     // auto: Space pauses and plays; else it is the next line
let asks = '', since = 0;     // the question on the page, and since when: a press meant for what was there before doesn't answer it
let size = SIZES.includes(+keep.get('prompter-size')) ? +keep.get('prompter-size') : 1;

// ---------- the program ----------
let toastT = 0;
function toast(msg, bad) {
  if (!msg) return;
  const t = $('#toast'); t.textContent = msg; t.className = bad ? 'bad' : ''; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, bad ? 4500 : 2000);
}
const post = async (path, body) => (await fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body || {}), signal: AbortSignal.timeout(4000) })).json();
let asked = 0, sending = false, polling = false;       // asked: an answer from before a press is not shown after it
async function poll() {
  if (polling || sending || document.hidden) return;
  polling = true;
  const n = asked;
  try {
    const r = await fetch('/teleprompter/state?reading=1', { signal: AbortSignal.timeout(1500) });
    const j = r.ok && await r.json();
    if (st && j && j.page !== st.page) location.reload();        // the program was started again
    if (!j) fails++; else if (n === asked) { st = j; fails = 0; }
  } catch (e) { fails++; }
  polling = false;
  render();
}
async function act(what, more) {
  if (sending) return;           // one press at a time: a clicker that sends two is one step
  sending = true; asked++;
  const s = st && st.script;
  try { const j = await post('/teleprompter/do', { do: what, ...(s ? { run: s.run, at: s.at } : {}), ...more }); toast(j.msg, !j.ok); st = j; fails = 0; } catch (e) { fails++; toast('No answer from the Mac.', true); }
  sending = false;
  if (what === 'close') loadList();
  render();
}
async function loadList() {
  if (document.hidden || (st && st.script)) return;
  try { const r = await fetch('/teleprompter/scripts'); if (r.ok) list = await r.json(); render(); } catch (e) { /* asked again */ }
}
function stop() { post('/stop').then(j => toast(j.msg, !j.ok)).catch(() => toast('No answer from the Mac.', true)).finally(poll); }

// ---------- the page ----------
const html = new WeakMap();
function put(el, h) { if (html.get(el) !== h) { html.set(el, h); el.innerHTML = h; } }
const text = (el, t) => { if (el.textContent !== t) el.textContent = t; };
const time = s => s < 60 ? `${s} seconds` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} min`;
const warn = l => l.map(p => `<div class="warn">${esc(p)}</div>`).join('');
const wordly = t => esc(t).replace(/\S+/g, '<w>$&</w>');
const words = s => (s.do ? `<div class="do${s.say ? ' with' : ''}"><i>DO THIS</i>${esc(s.do)}</div>` : '') + (s.say ? `<div class="say">${wordly(s.say)}</div>` : '') + (!s.do && !s.say ? '<div class="pause">Pause</div>' : '');

function listPage() {
  if (!list) return '';
  const all = list.scripts;
  return `<div class="page"><h2>Scripts</h2>${all.length ? '' : `<p>None yet. Ask your AI agent to write one, for example: “Make me a teleprompter script about my new lamp.” It turns up here.</p>`}
    ${all.map(s => s.bad ? `<div class="sc"><b>${esc(s.file)}</b><span class="amb">Can’t be used: ${esc(s.bad)}. Ask your agent to fix it.</span></div>`
      : `<button class="sc" data-open="${esc(s.file)}"><b>${esc(s.title)}</b><span>About ${time(s.total)}</span>${s.problems.length ? ` <span class="amb">· ${s.problems.length === 1 ? '1 camera change' : s.problems.length + ' camera changes'} to check</span>` : ''}</button>`).join('')}
    <div class="more">${inOBS && here ? '<button data-act="browser">Open in my browser</button>' : ''}${here && list.address ? `<button data-act="qr">${showQR ? 'Hide the code' : 'On my phone'}</button>` : ''}</div>
    ${showQR && list.address ? `<img class="qr" src="/teleprompter/qr.svg?${esc(list.address)}" alt="Code that opens the teleprompter on a phone"><p>Scan this with your phone, on the same Wi-Fi as this Mac, or type:<br><span class="addr">${esc(list.address)}</span></p>` : ''}
    <p class="small muted">All devices show the same script at the same place.</p></div>`;
}
const homePage = s => `<div class="home"><h2>${esc(s.title)}</h2>${warn(s.problems)}
  <button data-do="play" class="start">Start</button>
  <p>3, 2, 1, then say each word as it fills up. About ${time(s.total)}.</p>
  <div class="pair" title="Reading speed, words a minute"><button data-speed="-10" aria-label="Slower">−</button><span>Speed ${st.speed}</span><button data-speed="10" aria-label="Faster">+</button></div>
  <p class="blue">Blue is what to do: don’t read it out.</p>
  <button data-do="next" class="other">I’ll tap through it</button>
  <p class="hint keys"><span><b>Space</b> pause</span> <span><b>→</b> next</span> <span><b>←</b> back</span> <span><b>R</b> back to start</span> <span><b>Esc</b> stop camera</span></p>
  ${awake ? '' : '<p class="hint">This screen may turn itself off. Set it to stay on while you film.</p>'}</div>`;
// ---------- recording in OBS: asked before the start, at the end and at Back to start; the answers go to the program ----------
const answer = (q, what, t, main) => `<button data-answer="${what}" data-q="${q.id}" class="${main ? 'start' : 'other'}">${t}</button>`;
const asking = (h, p, buttons) => `<div class="home ask"><h2>${h}</h2>${p ? `<p>${p}</p>` : ''}${buttons || ''}</div>`;
function startAsk(q, rec) {
  const without = main => answer(q, 'start', 'Start without recording', main);
  if (q.busy) return asking('Starting the recording…', '3, 2, 1 comes when OBS is recording.');
  if (rec === 'on') return asking('OBS is recording now.', '', '<button data-do="play" class="start">Start</button>');
  if (!rec) return asking('OBS is not connected.', 'So nothing can be recorded from here.', without(true));
  if (q.why) return asking('OBS is not recording.', esc(q.why), answer(q, 'record', 'Try again', true) + without());
  if (rec === 'paused') return asking('The recording in OBS is paused.', '', answer(q, 'record', 'Resume and start', true) + without());
  return asking('You’re not recording in OBS.', '', answer(q, 'record', 'Record and start', true) + without());
}
function stopAsk(q, rec) {
  if (rec === 'stopping' || q.busy) return asking('Stopping the recording…', esc(q.why));
  return asking('Stop recording?', q.why ? esc(q.why) : (st.script.at < 0 ? '' : 'That was the last line. ') + (rec === 'paused' ? 'The recording in OBS is paused.' : 'OBS is still recording.'),
    answer(q, 'end', q.why ? 'Try again' : 'Stop recording', true) + answer(q, 'keep', 'Keep recording'));
}
const REC = { on: 'REC', paused: 'REC paused', stopping: 'Stopping…', off: 'Not recording' };
const ENDED = { on: 'OBS is still recording.', paused: 'The recording in OBS is paused.', stopping: 'Stopping the recording…', off: 'Recording stopped.' };
const endPage = () => st.ask && st.recording ? stopAsk(st.ask, st.recording) : `<div class="home"><h2>The end</h2>${st.was ? `<p>${ENDED[st.recording] || 'OBS is not connected. Look there whether it is still recording.'}</p>` : ''}<button data-do="again" class="start">Back to start</button><button data-do="close" class="other">All scripts</button></div>`;
const mins = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

function render() {
  const s = st && st.script, on = !!s && s.at >= 0 && s.at < s.steps.length, lead = !!s && s.at < 0 && st.playing, step = on ? s.steps[s.at] : null, after = s && s.steps[s.at + 1];
  if (st && st.playing) auto = true; else if (!s || s.at < 0) auto = false;
  const gone = fails > 4 ? 'No connection to the Mac' : '', c = (st && st.camera) || {}, note = s && (st.note || c.skipped);
  // what the camera does; before the first line only when there is something to say
  const cam = on || gone || !!note;
  text($('#title'), s ? s.title : 'Teleprompter'); $('#title').hidden = cam; $('#cam').hidden = !cam;
  $('#cam').className = gone || note ? 'bad' : c.now || ''; text($('#cam span'), gone || note || c.text || ''); $('#cam span').title = gone || note || '';
  const offer = $('#cam button'); offer.hidden = !c.offer || !!gone || !on; if (c.offer) text(offer, `Go to ${c.offer}`);
  $('#page').hidden = on || lead; $('#stage').hidden = $('#ctl').hidden = !on; $('#foot').hidden = !s; $('#foot').classList.toggle('bare', !on); $('#count').hidden = !lead;
  if (!on && !lead) put($('#page'), !st ? (gone ? '' : '<p class="muted">Connecting…</p>') : !s ? listPage() : s.at < 0 ? (!st.ask ? homePage(s) : st.ask.of === 'stop' ? stopAsk(st.ask, st.recording) : startAsk(st.ask, st.recording)) : endPage());
  const q = st && st.ask ? JSON.stringify([st.ask, st.recording]) : '';
  if (q !== asks) { asks = q; since = Date.now(); }
  const key = s ? `${s.run}.${s.at}` : 'list';
  if (key !== shown) { if (s && shown.startsWith(`${s.run}.`)) since = Date.now(); shown = key; $('#page').scrollTop = 0; if (on) { put($('#text'), ''); put($('#text'), words(step)); fit(); } }
  document.body.classList.toggle('quiet', !!(on && st.playing) && Date.now() > peek);
  if (on) {
    put($('#next'), after ? `${after.do ? `<i>${esc(after.do)}</i> ` : ''}${esc(after.say || (after.do ? '' : 'Pause'))}` : '');
    text($('#part'), `${s.at + 1} / ${s.steps.length}`);
    $('#line').classList.toggle('blank', !st.playing && !s.done);
  }
  if (s) { text($('#rec'), gone ? 'Not known' : REC[st.recording] || 'No OBS'); $('#rec').className = !gone && st.recording || ''; }
  if (st) { text($('#play'), st.playing ? 'Pause' : 'Play'); $('#play').dataset.do = st.playing ? 'pause' : 'play'; text($('#speed'), `Speed ${st.speed}`); }
  draw();
}
// The biggest letters with which the line fits; A− and A+ change where that starts
function fit() {
  const box = $('#now'), el = $('#text'), w = box.clientWidth, h = box.clientHeight;
  if (!w || !h) return;
  let px = Math.min(h / 2.36, innerWidth * (innerWidth < 700 ? 0.125 : 0.085)) * size;
  for (; px > 14; px *= 0.96) { el.style.fontSize = px + 'px'; if (el.scrollWidth <= w + 1 && el.offsetHeight <= h) break; }
}

// ---------- what runs: the words fill up, the seconds count ----------
// The program says how much of the line is over; between two answers it goes on here. What there is to do comes first: it is
// read in silence. Long words and the ends of sentences take longer
const clock = { key: '', done: 0, t: 0, from: null, at: 0 };
const count = t => (t || '').split(/\s+/).filter(Boolean).length;
const rest = w => /[.!?…:]["”’)]*$/.test(w) ? 6 : /[,;–—]$/.test(w) ? 3 : 0;
const width = (el, k) => { el.style.width = `${(k * 100).toFixed(2)}%`; };
function draw() {
  const s = st && st.script; if (!s || s.at >= s.steps.length) return;
  const t = performance.now(), key = `${s.run}.${s.at}`;
  if (clock.key !== key) Object.assign(clock, { key, at: 0, from: null });
  if (clock.from !== st) Object.assign(clock, { from: st, done: s.done, t });
  const gone = st.playing ? (t - clock.t) / 1000 : 0;
  if (s.at < 0) { if (s.lead !== null) text($('#count'), String(Math.max(1, Math.ceil(s.lead - gone)))); return; }
  const step = s.steps[s.at], now = Math.min(1, clock.done + gone / step.secs);
  if (now > clock.at || clock.at - now > 0.1) clock.at = now;       // an answer a little late doesn't take back a word
  const all = [...document.querySelectorAll('.say w')], says = count(step.say), before = says ? count(step.do) / (says + count(step.do)) : 0;
  let left = (clock.at - before) / (1 - before) * all.reduce((n, w) => n + w.textContent.length + 2 + rest(w.textContent), 0);
  for (const w of all) {
    const n = w.textContent.length + 2, p = Math.max(0, Math.min(1, left / n)).toFixed(3);
    if (w.dataset.p !== p) { w.dataset.p = p; w.style.setProperty('--p', p); }
    left -= n + rest(w.textContent);
  }
  width($('#line i'), clock.at);
  const over = s.steps.slice(0, s.at).reduce((n, x) => n + x.secs, 0) + clock.at * step.secs, total = s.steps.reduce((n, x) => n + x.secs, 0);
  width($('#prog i'), over / total); text($('#time'), `${mins(over)} / ${mins(total)}`);
  // the camera change that comes
  const n = st.camera && st.camera.coming, secs = n ? Math.max(0, n.seconds - gone) : 0, near = n && !n.skipped && (auto ? secs <= SOON_S : n.parts === 1);
  $('#cue').className = !n ? 'far' : n.skipped ? 'far skip' : near ? '' : 'far';
  $('#cue').style.setProperty('--k', auto ? Math.min(1, secs / SOON_S).toFixed(3) : 1);
  text($('#cue span'), !n ? '' : n.skipped ? `Will be skipped: ${n.name}` : auto ? (near ? `${n.name} ${Math.max(1, Math.ceil(secs))}` : `${n.name} in ${Math.ceil(secs)} s`) : near ? `Next: ${n.name}` : `${n.name} in ${n.parts} taps`);
}
(function run() { requestAnimationFrame(run); if (st && st.playing) draw(); })();
addEventListener('resize', fit);

// ---------- pressing ----------
function next() {
  const s = st && st.script;
  if (s && s.at < s.steps.length) act(s.at < 0 && !st.playing ? 'play' : 'next');
}
const calm = () => Date.now() - since > (st.ask && st.ask.of === 'stop' ? CALM_END_MS : CALM_MS);
// Keys at a question: before the start they do the main thing, so a clicker is enough. At “Stop recording?” they do nothing: presses in a row must not stop a recording
const main = () => { const b = $('#page .start'); if (b && calm() && st.ask.of === 'start') press({ target: b }); };
const space = () => { if (st.playing) act('pause'); else if (auto) act('play'); else next(); };
const again = () => act('again');
const EXTRA = { browser: () => post('/teleprompter/browser').then(j => toast(j.msg, !j.ok)).catch(() => toast('No answer from the Mac.', true)), qr: () => { showQR = !showQR; render(); } };
function press(e) {
  const b = e.target.closest('button'), s = st && st.script;
  if (!b) { if (s && e.target.closest('#stage, #count')) next(); return; }
  if (e.detail) b.blur();
  const d = b.dataset;
  if (b.closest('#page') && !calm()) return;
  if (b.id === 'stop') stop();
  else if (b.id === 'back') { if (!s) location.href = '/'; else if (s.at >= 0 || st.playing) again(); else if (!st.ask) act('close'); else if (st.ask.of === 'start') act('back'); }     // one page back; “Stop recording?” wants its answer first
  else if (d.answer) act(d.answer, { q: +d.q });
  else if (d.do) act(d.do);
  else if (d.open) act('open', { file: d.open });
  else if (d.act) EXTRA[d.act]();
  else if (d.size) { size = SIZES[Math.max(0, Math.min(SIZES.length - 1, SIZES.indexOf(size) + +d.size))]; keep.set('prompter-size', size); fit(); }
  else if (d.speed && st) act('speed', { value: st.speed + +d.speed });
}
// As in the panel (panel.js says why): an OBS dock does not always hand over the letting go of the mouse, so it counts when
// pressed, and after a right-click in OBS it gives no pointer events. A finger may be about to scroll: it counts as a tap; Stop at once
let touch = false;
document.addEventListener('mousedown', e => { if (e.target.closest('button')) e.preventDefault(); if (!e.button && e.buttons & ~1) press(e); }, true);      // no focus: Space stays "next"
document.addEventListener('pointerdown', e => { touch = e.pointerType === 'touch'; if (!e.button && (!touch || e.target.closest('#stop'))) press(e); });
document.addEventListener('click', e => { if (!e.detail || (touch && !e.target.closest('#stop'))) press(e); });
document.addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === 'Escape') { stop(); return; }
  if ((e.key === ' ' || e.key === 'Enter') && e.target.closest('button')) { if (e.repeat) e.preventDefault(); return; }      // chosen with Tab: it presses it
  const go = st && st.ask && st.script ? { ' ': main, Enter: main, ArrowRight: main, PageDown: main, r: again, R: again, ArrowLeft: () => act('back'), PageUp: () => act('back') }[e.key] : { ' ': space, r: again, R: again, ArrowRight: next, PageDown: next, ArrowLeft: () => act('back'), PageUp: () => act('back') }[e.key];
  if (!go || !(st && st.script)) return;
  e.preventDefault();
  if (!e.repeat) go();
});
addEventListener('mousemove', e => { if (Math.abs(e.movementX) + Math.abs(e.movementY) < 3) return; peek = Date.now() + 1800; document.body.classList.remove('quiet'); });
document.addEventListener('contextmenu', e => e.preventDefault());

// ---------- the screen stays on: only where the browser allows it, which a phone does not for a page without https ----------
async function stayAwake() {
  if (!navigator.wakeLock || document.hidden || awake) return;
  try { awake = await navigator.wakeLock.request('screen'); awake.addEventListener('release', () => { awake = null; }); render(); } catch (e) { /* the page says so */ }
}
document.addEventListener('visibilitychange', () => { stayAwake(); poll(); loadList(); });
setInterval(poll, POLL_MS); setInterval(loadList, LIST_MS);
stayAwake(); poll().then(loadList);
