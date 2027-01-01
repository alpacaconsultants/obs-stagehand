// The controller in use (Gamepad API): which pad, its family, and what the page shows for its buttons.
// Loaded before the panel's own panel.js.
let padKind = 'xbox';   // its family (PADS: what the page shows for it), the one last used
// what the page shows for each family: the label on a badge (and in text), its colour (PlayStation's shapes);
// found by the pad's id, the first that matches; any other pad: Xbox's
const PS_LOOK = {
  label: { confirm: '✕', back: '○', skip: '□', mark: '△', talk: 'L1', stickyZoom: 'R1', lock: 'R2', invertY: 'Share', menu: 'Options', moveStick: 'R', zoomStick: 'L' },
  tint: { confirm: 'ps-x', back: 'ps-o', skip: 'ps-s', mark: 'ps-t' },
  img: { lock: 'playstation_trigger_r2', back: 'playstation_button_color_circle', talk: 'playstation_trigger_l1',
    skip: 'playstation_button_color_square', moveStick: 'playstation_stick_r', zoomStick: 'playstation_stick_l_vertical' },
};
const PADS = {
  xbox: { match: /xbox|045e/i,
    label: { confirm: 'A', back: 'B', skip: 'X', mark: 'Y', talk: 'LB', stickyZoom: 'RB', lock: 'RT', invertY: 'View', menu: 'Menu', moveStick: 'R', zoomStick: 'L' },
    tint: {},
    img: { lock: 'xbox_rt', back: 'xbox_button_color_b', talk: 'xbox_lb', skip: 'xbox_button_color_x', moveStick: 'xbox_stick_r', zoomStick: 'xbox_stick_l_vertical' } },
  ps5: { match: /dualsense|0ce6|0df2/i, ...PS_LOOK, label: { ...PS_LOOK.label, invertY: 'Create' } }, // before ps4: a DualSense's id has 054c too
  ps4: { match: /054c|dualshock|dualsense|playstation|^wireless controller/i, ...PS_LOOK },
};
const padKindOf = p => Object.keys(PADS).find(k => PADS[k].match.test(p.id)) || 'xbox';
const padLabel = action => PADS[padKind].label[action];
const padImg = action => PADS[padKind].img[action];
// a badge: round for one letter or shape, a pill for a word (LB, R2, Share); a PlayStation shape in its colour
const padBadge = action => {
  const t = padLabel(action), tint = PADS[padKind].tint[action];
  return `<i class="pb${[...t].length > 1 ? ' w' : ''}${tint ? ' ' + tint : ''}">${t}</i>`;
};
// ---------- which pad ----------
// pads the browser said are gone (gamepaddisconnected), by index, until it says one is back (gamepadconnected):
// after a Bluetooth drop getGamepads() can keep a stale entry (still "connected", the last stick values frozen)
const padGone = new Set();
// two pads on: the page follows the one last used (a button pressed, a stick moved past ACTIVE, from rest). What each pad had on last time, by index: a control held (or a stick resting off centre) is not a use.
// A stick counts past PAD_USE, a deliberate push, not ACTIVE: a resting stick can drift to ~0.1 and must not take the page
const PAD_USE = 0.5;
let padLast = null; const padOnBefore = new Map();
const padUsed = p => p.buttons.map((b, i) => (b.pressed || b.value > 0.5) && 'b' + i).concat(p.axes.map((a, i) => Math.abs(a) > PAD_USE && 'a' + i)).filter(Boolean);
function pickPad() {
  const ps = [...(navigator.getGamepads ? navigator.getGamepads() : [])].filter(p => p && p.connected && !padGone.has(p.index));
  for (const p of ps) {
    const now = padUsed(p), was = padOnBefore.get(p.index) || [];
    if (now.some(c => !was.includes(c))) padLast = p.index;
    padOnBefore.set(p.index, now);
  }
  return ps.find(p => p.index === padLast) || ps[0] || null;
}
const pressed = (p, i) => !!(p.buttons[i] && (p.buttons[i].pressed || p.buttons[i].value > 0.5));
addEventListener('gamepaddisconnected', e => { if (e.gamepad) padGone.add(e.gamepad.index); });
addEventListener('gamepadconnected', e => { if (e.gamepad) padGone.delete(e.gamepad.index); });
