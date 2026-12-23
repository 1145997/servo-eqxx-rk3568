// Smoke test du client web : EXÉCUTE appli-web/app.js avec un DOM factice
// pour attraper les erreurs d'initialisation que `node --check` ne voit pas
// (TDZ « cannot access before initialization », id manquant, etc. — l'une
// d'elles a tué toute la page au chargement le 2026-08-21).
//
// Lancement : node tests/smoke_appli_web.mjs   (côté PC, node ≥ 18)

const elem = () => ({
  addEventListener: () => {},
  classList: { toggle: () => {}, remove: () => {}, add: () => {} },
  style: {},
  getContext: () => new Proxy({}, {
    get: () => () => ({ width: 0 }),
    set: () => true,
  }),
  checked: false, hidden: false, textContent: "", src: "",
  width: 0, height: 0,
  clientWidth: 640, clientHeight: 360, naturalWidth: 0, naturalHeight: 0,
});

globalThis.document = {
  getElementById: () => elem(),
  addEventListener: () => {},
  documentElement: elem(),
  visibilityState: "visible",
};
globalThis.window = globalThis;
globalThis.location = { protocol: "https:", host: "test" };
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
// node ≥ 21 expose déjà un navigator (getter en lecture seule) → defineProperty
Object.defineProperty(globalThis, "navigator", {
  value: { getGamepads: () => [] },  // ni wakeLock ni serviceWorker
  configurable: true,
});
globalThis.isSecureContext = false;
globalThis.EventSource = class { constructor() {} };
globalThis.WebSocket = class { constructor() {} };
globalThis.ResizeObserver = class { observe() {} };
globalThis.screen = { orientation: { lock: async () => {} } };
globalThis.devicePixelRatio = 1;

// Exécuter une passe de chaque boucle (rAF : 2 tours puis stop ; ticker : 1 tour)
let raf = 0;
globalThis.requestAnimationFrame = (cb) => { if (raf++ < 2) cb(16 * raf); };
globalThis.setInterval = (cb) => { cb(); return 0; };
globalThis.setTimeout = () => 0;

await import("../appli-web/app.js");
console.log("smoke appli-web OK (init + 1 frame sans exception)");
