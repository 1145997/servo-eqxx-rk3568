// Service worker minimal — requis pour l'installabilité PWA (étape 4).
// AUCUNE mise en cache volontairement : /stream et /events sont des flux
// infinis, et les fichiers statiques viennent du checkout git de la Jetson
// (toujours frais après un deploy, Cache-Control: no-cache côté serveur).
// Le handler fetch vide laisse le navigateur faire ses requêtes normalement.

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(clients.claim()));
self.addEventListener("fetch", () => {});
