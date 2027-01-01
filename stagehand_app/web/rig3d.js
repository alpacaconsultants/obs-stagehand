// The drawn camera on its motorised head (two units: one turns, one tilts), for the animation. Three.js (MIT, three/).
import * as T from './three/three.min.js';

export function makeRig({ ink = 0x0b0f14, light = 0xe9edf2, dark = 0x2b333d, accent = 0xf26b21 } = {}) {
  const ramp = new T.DataTexture(new Uint8Array([120, 120, 120, 255, 190, 190, 190, 255, 255, 255, 255, 255]), 3, 1);
  ramp.minFilter = ramp.magFilter = T.NearestFilter; ramp.needsUpdate = true;
  const mat = c => new T.MeshToonMaterial({ color: c, gradientMap: ramp });
  const line = new T.LineBasicMaterial({ color: ink });
  const add = (parent, geo, c, x = 0, y = 0, z = 0, rx = 0, rz = 0) => {
    const m = new T.Mesh(geo, mat(c)); m.position.set(x, y, z); m.rotation.set(rx, 0, rz);
    m.add(new T.LineSegments(new T.EdgesGeometry(geo, 28), line)); parent.add(m); return m;
  };
  const box = (w, h, d, r = 0.03) => new T.RoundedBoxGeometry ? new T.RoundedBoxGeometry(w, h, d, 3, r) : new T.BoxGeometry(w, h, d);
  const root = new T.Group(), pan = new T.Group(), tilt = new T.Group();
  // the stand and the lower unit: they stay
  add(root, new T.CylinderGeometry(0.30, 0.34, 0.05, 40), dark, 0, 0.025);
  add(root, new T.CylinderGeometry(0.07, 0.07, 0.10, 24), dark, 0, 0.10);
  // the pan unit's upper half turns, with an orange mark that shows it
  pan.position.y = 0.15; root.add(pan);
  add(pan, box(0.34, 0.13, 0.34), light, 0, 0.065);
  add(pan, new T.CylinderGeometry(0.172, 0.172, 0.02, 40), accent, 0, 0.14);
  add(pan, box(0.40, 0.05, 0.24), dark, 0.05, 0.175);
  add(pan, box(0.05, 0.42, 0.24), dark, 0.25, 0.37);
  // the tilt unit on its side
  add(pan, box(0.12, 0.26, 0.26), light, 0.17, 0.42);
  tilt.position.set(0.02, 0.42, 0); pan.add(tilt);
  add(tilt, new T.CylinderGeometry(0.10, 0.10, 0.05, 32), accent, 0.075, 0, 0, 0, Math.PI / 2);
  add(tilt, box(0.30, 0.03, 0.34, 0.012), dark, -0.09, -0.06, -0.02);
  // the camera
  add(tilt, box(0.27, 0.23, 0.36, 0.03), dark, -0.10, 0.075, 0.02);
  add(tilt, box(0.14, 0.07, 0.17, 0.02), dark, -0.10, 0.22, -0.02);
  add(tilt, box(0.17, 0.12, 0.02, 0.01), 0x7fc8e8, -0.115, 0.08, 0.205);          // its screen, towards us
  const tally = add(tilt, new T.SphereGeometry(0.018, 16, 12), 0xff3040, 0.0, 0.235, 0.09);
  add(tilt, new T.CylinderGeometry(0.105, 0.105, 0.12, 40), light, -0.10, 0.075, -0.21, Math.PI / 2);
  const barrel = new T.Group(); tilt.add(barrel);
  add(barrel, new T.CylinderGeometry(0.088, 0.088, 0.20, 40), dark, -0.10, 0.075, -0.30, Math.PI / 2);
  add(barrel, new T.CylinderGeometry(0.094, 0.094, 0.03, 40), accent, -0.10, 0.075, -0.385, Math.PI / 2);
  add(barrel, new T.CylinderGeometry(0.075, 0.075, 0.012, 40), 0x9fd8f0, -0.10, 0.075, -0.402, Math.PI / 2);
  const eye = new T.Object3D(); eye.position.set(-0.10, 0.075, -0.41); barrel.add(eye);
  root.traverse(o => { if (o.isMesh) o.castShadow = true; });
  return {
    root, eye, tally,
    /** pan: degrees to the right, tilt: degrees up, zoom: 0 (wide) .. 1 (close) */
    set(p, t, z) { pan.rotation.y = -p * Math.PI / 180; tilt.rotation.x = t * Math.PI / 180; barrel.position.z = -0.16 * z; },
  };
}
export { T };
