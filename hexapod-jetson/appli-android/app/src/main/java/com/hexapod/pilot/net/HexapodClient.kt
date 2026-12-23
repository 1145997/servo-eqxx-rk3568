package com.hexapod.pilot.net

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.view.Surface
import com.hexapod.pilot.pad.GamepadState
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONObject
import java.util.Collections
import java.util.concurrent.TimeUnit

/** Télémétrie du /events (docs/PROTOCOL.md). */
data class Telemetry(
    val v: Double? = null,
    val i: Double? = null,
    val mode: String = "",
    val gait: String = "",
    val torque: Boolean = false,
)

/**
 * Une action du robot et la touche qui la déclenche (GET /mapping).
 * `libelle` nomme la touche (« Croix »), `libelleAction` l'action (« Sit »)
 * — les deux viennent du robot, seul détenteur de la config.
 */
data class Touche(val action: String, val touche: String,
                  val libelle: String, val libelleAction: String,
                  val verrouille: Boolean)

/** Réponse d'un remappage : raison vide = assigné. */
data class ResultatRemap(val raison: String, val touches: List<Touche>?)

/** Boîte de détection normalisée [0,1] (x,y = coin haut-gauche). */
data class Detection(val cls: String, val score: Double,
                     val x: Double, val y: Double, val w: Double, val h: Double)

/**
 * Client du serveur de flux hexapod : MJPEG (/stream), SSE (/events),
 * WS montant (/input), au même protocole que le client web.
 *
 * Supervision : tout tourne tant que start() est actif ; chaque flux qui tombe
 * est relancé après 2 s pendant une fenêtre de 30 s depuis le dernier signe de
 * vie (même règle que le client web), puis tout s'arrête jusqu'à retryNow().
 */
class HexapodClient(baseUrl: String, private val pad: GamepadState) {

    val base = baseUrl.trimEnd('/')

    private val http = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)   // flux infinis
        .build()

    val frame = MutableStateFlow<Bitmap?>(null)
    /** Dimensions du flux H.264 décodé — pour le letterbox et les
     *  incrustations de l'UI (640×360 par contrat, le crop décodeur fait foi). */
    val videoDims = MutableStateFlow(640 to 360)
    /** Repli vidéo (PLAN_H264 étape 6) : true = MJPEG (/stream), false =
     *  H.264 (WS /video, défaut). Basculable à chaud — le chemin en cours se
     *  termine à sa prochaine itération et videoLoop lance l'autre, sans
     *  jamais les deux à la fois sur la radio. Persisté par MainActivity. */
    val videoMjpeg = MutableStateFlow(false)
    val telemetry = MutableStateFlow(Telemetry())
    val detections = MutableStateFlow<List<Detection>>(emptyList())
    /** "ok" | "reconnexion" | "halte" */
    val health: StateFlow<String> get() = _health
    private val _health = MutableStateFlow("reconnexion")
    val inputStatus = MutableStateFlow("off")   // off | connexion | pilote
    /** Dernière action manette telle que le ROBOT l'a comprise (après son
     *  mapping) : (nom, numéro d'ordre). Le numéro change même si l'action
     *  est répétée — c'est lui qui déclenche l'affichage. */
    val lastAction = MutableStateFlow("" to 0)

    @Volatile private var lastAliveMs = 0L
    @Volatile private var retryBaseMs = System.currentTimeMillis()
    private var jobs = mutableListOf<Job>()

    /** Surface de rendu H.264, posée par l'UI (SurfaceView). */
    @Volatile private var videoSurface: Surface? = null
    @Volatile private var decodeur: VideoH264? = null

    /**
     * Appels de flux en cours (/stream, /events).
     *
     * Annuler le job coroutine NE SUFFIT PAS : la boucle de lecture est bloquée
     * dans un read socket, qui n'est pas un point de suspension — l'annulation
     * étant coopérative, elle ne l'interrompt jamais. Sans fermer l'appel, le
     * lecteur survivait à stop() et continuait de décoder 20 images/s pour
     * toujours ; chaque reconnexion en ajoutait un. Constaté sur le téléphone :
     * 5 sockets ouvertes vers :8080 pour 3 attendues, 75 % de CPU, image figée
     * (plusieurs lecteurs écrivant `frame` chacun avec son retard) et HUD en
     * retard de plusieurs secondes (le thread UI ne suivait plus).
     */
    private val appels = Collections.synchronizedList(mutableListOf<Call>())

    companion object {
        const val RETRY_WINDOW_MS = 30_000L
        /** Le moteur diffuse les noms réseau des gaits — affichage lisible. */
        val GAIT_LABELS = mapOf(
            "walk1" to "tripod", "walk2" to "ripple", "walk3" to "wave",
            "walk15" to "amble", "walk25" to "ripple-ext", "walkwave" to "seq")
    }

    fun start(scope: CoroutineScope) {
        stop()
        retryBaseMs = System.currentTimeMillis()
        // Vidéo : H.264 (WS /video) par défaut, MJPEG si le repli est activé
        // (videoMjpeg, menu AFFICHAGE). videoLoop n'en fait tourner qu'UN :
        // les deux ensemble cumuleraient 6,1 + 1 Mbit/s sur le lien radio.
        jobs += scope.launch(Dispatchers.IO) { videoLoop() }
        jobs += scope.launch(Dispatchers.IO) { superviseLoop { runEvents() } }
        jobs += scope.launch(Dispatchers.IO) { inputLoop() }
        jobs += scope.launch(Dispatchers.IO) { healthLoop() }
    }

    /** Posée/retirée par la SurfaceView de l'UI. Retrait (null) : le décodeur
     *  est libéré ICI, en synchrone — au retour de surfaceDestroyed la
     *  Surface ne doit plus être utilisée (contrat Android). */
    fun attachVideoSurface(s: Surface?) {
        videoSurface = s
        if (s == null) {
            decodeur?.release()
            decodeur = null
        }
    }

    fun stop() {
        jobs.forEach { it.cancel() }
        jobs.clear()
        // Fermer les sockets : c'est CE geste qui débloque les lectures et
        // laisse mourir les boucles (cf. commentaire de `appels`).
        appels.toList().forEach { it.cancel() }
    }

    /** Exécute un appel de flux en le gardant joignable par stop(). */
    private inline fun <T> surAppel(url: String, bloc: (Response) -> T): T {
        val call = http.newCall(Request.Builder().url(url).build())
        appels += call
        val resp = call.execute()
        try {
            return bloc(resp)
        } finally {
            resp.close()
            appels -= call
        }
    }

    /** Commande robot du menu (mode, gait…) — route POST /command, relayée
     *  au moteur par le socket du pilote. */
    fun envoyerCommande(cmd: String) {
        try {
            http.newCall(
                Request.Builder().url("$base/command")
                    .post(JSONObject().put("cmd", cmd).toString()
                        .toRequestBody("application/json".toMediaType())).build()
            ).execute().close()
        } catch (e: Exception) {
            // Sans effet : le HUD reflétera l'état réel au prochain /events.
        }
    }

    /** Relance la caméra du robot. Bloquant.
     *
     *  Adressé au ROBOT (POST /camera) et non au lanceur : lui seul peut
     *  arrêter son pipeline AVANT de redémarrer le démon Argus. Redémarrer ce
     *  démon sous une GUI qui tient une session Argus casse son client — la
     *  liaison tombait juste après l'appui sur le bouton (constaté). */
    fun relancerCamera(): String = try {
        http.newCall(
            Request.Builder().url("$base/camera")
                .post("{}".toRequestBody("application/json".toMediaType())).build()
        ).execute().use { r ->
            val o = runCatching { JSONObject(r.body!!.string()) }.getOrNull()
            o?.optString("message")?.ifEmpty { null } ?: "HTTP ${r.code}"
        }
    } catch (e: Exception) {
        "robot injoignable"
    }

    /** Touches du robot (GET /mapping). null = injoignable ou route absente.
     *  Appel BLOQUANT : à lancer depuis Dispatchers.IO. */
    fun chargerMapping(): List<Touche>? = try {
        http.newCall(Request.Builder().url("$base/mapping").build()).execute().use { r ->
            if (r.isSuccessful) lireTouches(JSONObject(r.body!!.string())) else null
        }
    } catch (e: Exception) {
        null
    }

    /** Assigne la touche `index` (standard mapping) à `action`. Bloquant.
     *  Le refus du robot (« Options est réservé au menu ») revient en 409 avec
     *  sa raison : c'est un message à afficher, pas une panne. */
    fun assignerTouche(action: String, index: Int): ResultatRemap = try {
        val corps = JSONObject().put("action", action).put("index", index)
        http.newCall(
            Request.Builder().url("$base/mapping")
                .post(corps.toString().toRequestBody("application/json".toMediaType()))
                .build()
        ).execute().use { r ->
            val json = JSONObject(r.body!!.string())
            if (r.isSuccessful) ResultatRemap("", lireTouches(json))
            else ResultatRemap(json.optString("raison", "refusé"), null)
        }
    } catch (e: Exception) {
        ResultatRemap("robot injoignable", null)
    }

    private fun lireTouches(json: JSONObject): List<Touche> {
        val tab = json.optJSONArray("touches") ?: return emptyList()
        return (0 until tab.length()).map { i ->
            val o = tab.getJSONObject(i)
            Touche(
                action = o.optString("action"),
                touche = o.optString("touche"),
                libelle = o.optString("libelle"),
                libelleAction = o.optString("libelle_action", o.optString("action")),
                verrouille = o.optBoolean("verrouille"),
            )
        }
    }

    fun retryNow() {
        retryBaseMs = System.currentTimeMillis()
        _health.value = "reconnexion"
    }

    private fun halted(): Boolean {
        val aliveBase = maxOf(lastAliveMs, retryBaseMs)
        return System.currentTimeMillis() - aliveBase > RETRY_WINDOW_MS
    }

    private suspend fun superviseLoop(run: suspend () -> Unit) {
        while (currentScopeActive()) {
            if (halted()) { delay(500); continue }
            try {
                run()
            } catch (e: Exception) {
                // flux tombé (réseau, serveur arrêté…) : on retentera
            }
            delay(2000)
        }
    }

    private suspend fun healthLoop() {
        while (currentScopeActive()) {
            val age = System.currentTimeMillis() - lastAliveMs
            _health.value = when {
                age < 3000 -> "ok"
                halted() -> "halte"
                else -> "reconnexion"
            }
            delay(500)
        }
    }

    private suspend fun currentScopeActive(): Boolean {
        return kotlinx.coroutines.currentCoroutineContext().isActive
    }

    // ── WS /video : H.264 → MediaCodec → Surface (PLAN_H264 étape 3) ──
    //
    // Remplace le lecteur MJPEG comme chemin vidéo par défaut : même image
    // pour ~6× moins de débit radio (1 Mbit/s au lieu de 6,1). Une connexion
    // = un décodeur : le serveur ouvre chaque connexion par SPS/PPS + image
    // clé, donc aucun état à rattraper ; sur erreur codec, surface perdue ou
    // coupure WS on referme TOUT et on se reconnecte (≤ 2 s de noir, le prix
    // de la simplicité — pas de rattrapage en plein GOP d'un codec à état).

    private suspend fun videoLoop() {
        while (currentScopeActive()) {
            if (halted()) {
                delay(500)
                continue
            }
            if (videoMjpeg.value) {
                try {
                    runMjpeg()
                } catch (e: Exception) {
                    // flux tombé (réseau, serveur arrêté…) : on retentera
                }
                // La dernière image MJPEG ne doit pas rester affichée
                // PAR-DESSUS la SurfaceView après une bascule vers le H.264.
                if (!videoMjpeg.value) frame.value = null
                else delay(2000)
            } else {
                runVideo264()
            }
        }
    }

    private suspend fun runVideo264() {
        val surface = videoSurface
        if (surface == null || !surface.isValid) {
            delay(500)
            return
        }
        var fini = false
        val dec = try {
            VideoH264(
                surface,
                onFrame = { lastAliveMs = System.currentTimeMillis() },
                onDims = { w, h -> videoDims.value = w to h },
                onDead = { fini = true },
            )
        } catch (e: Exception) {
            delay(2000)             // décodeur AVC indisponible ?
            return
        }
        decodeur = dec
        val ws: WebSocket = http.newWebSocket(
            Request.Builder().url("$base/video").build(),
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                    dec.feed(bytes.toByteArray())
                }
                override fun onFailure(webSocket: WebSocket, t: Throwable,
                                       response: Response?) { fini = true }
                override fun onClosed(webSocket: WebSocket, code: Int,
                                      reason: String) { fini = true }
                override fun onClosing(webSocket: WebSocket, code: Int,
                                       reason: String) { fini = true }
            })
        try {
            while (!fini && videoSurface === surface && !videoMjpeg.value &&
                   currentScopeActive()) {
                delay(100)
            }
        } finally {
            ws.cancel()
            dec.release()           // idempotent (attachVideoSurface(null)
            if (decodeur === dec) decodeur = null   // a pu passer avant)
        }
        // Pas de délai si on vient de basculer vers le MJPEG : la bascule
        // du menu doit être quasi immédiate.
        if (!videoMjpeg.value) delay(2000)
    }

    // ── MJPEG /stream — le repli, activé par videoMjpeg (PLAN_H264 étape 6) ──

    private suspend fun runMjpeg() {
        surAppel("$base/stream") {
            if (!it.isSuccessful) throw IllegalStateException("stream HTTP ${it.code}")
            val src = it.body!!.source()
            var contentLength = -1
            // `currentScopeActive()` et pas `true` : la boucle doit pouvoir
            // s'arrêter d'elle-même à la frame suivante, même si la fermeture
            // de socket a été manquée. Même logique pour `videoMjpeg` : une
            // bascule vers le H.264 fait sortir à l'image suivante (≤ 50 ms
            // caméra en marche).
            while (currentScopeActive() && videoMjpeg.value) {
                val line = src.readUtf8LineStrict()
                when {
                    line.startsWith("Content-Length:", ignoreCase = true) ->
                        contentLength = line.substringAfter(':').trim().toInt()
                    line.isEmpty() && contentLength > 0 -> {
                        val bytes = src.readByteArray(contentLength.toLong())
                        contentLength = -1
                        val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                        if (bmp != null) {
                            frame.value = bmp
                            lastAliveMs = System.currentTimeMillis()
                        }
                    }
                }
            }
        }
    }

    // ── SSE /events ──

    private suspend fun runEvents() {
        surAppel("$base/events") {
            if (!it.isSuccessful) throw IllegalStateException("events HTTP ${it.code}")
            val src = it.body!!.source()
            while (currentScopeActive()) {
                val line = src.readUtf8LineStrict()
                if (!line.startsWith("data: ")) continue
                lastAliveMs = System.currentTimeMillis()
                val payload = JSONObject(line.substring(6))
                val t = payload.optJSONObject("telemetry")
                if (t != null && t.length() > 0) {
                    telemetry.value = Telemetry(
                        v = if (t.has("v")) t.getDouble("v") else null,
                        i = if (t.has("i")) t.getDouble("i") else null,
                        mode = t.optString("mode", ""),
                        gait = t.optString("gait", ""),
                        torque = t.optBoolean("torque", false),
                    )
                }
                payload.optJSONObject("action")?.let { a ->
                    val nom = a.optString("nom", "")
                    val seq = a.optInt("seq", 0)
                    if (nom.isNotEmpty() && seq != lastAction.value.second) {
                        lastAction.value = nom to seq
                    }
                }
                val dets = payload.optJSONArray("detections")
                detections.value = if (dets == null) emptyList() else
                    (0 until dets.length()).map { k ->
                        val d = dets.getJSONObject(k)
                        Detection(d.optString("cls", "?"), d.optDouble("score", 0.0),
                                  d.optDouble("x", 0.0), d.optDouble("y", 0.0),
                                  d.optDouble("w", 0.0), d.optDouble("h", 0.0))
                    }
            }
        }
    }

    // ── WS /input : instantanés d'état manette à ~50 Hz ──

    private suspend fun inputLoop() {
        var seq = 0L
        while (currentScopeActive()) {
            if (!pad.present || halted()) {
                inputStatus.value = "off"
                delay(500)
                continue
            }
            inputStatus.value = "connexion"
            var open = false
            var closed = false
            val ws: WebSocket = http.newWebSocket(
                Request.Builder().url("$base/input").build(),
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: okhttp3.Response) { open = true }
                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: okhttp3.Response?) { closed = true }
                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { closed = true }
                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { closed = true }
                })
            try {
                // attendre l'ouverture (409 possible : pilotage déjà pris → retry)
                var waited = 0
                while (!open && !closed && waited < 4000) { delay(50); waited += 50 }
                while (open && !closed && pad.present && currentScopeActive()) {
                    inputStatus.value = "pilote"
                    ws.send(pad.toJson(seq++))
                    delay(20)   // ~50 Hz — la fraîcheur sert de battement (failsafe)
                }
            } finally {
                ws.cancel()
                inputStatus.value = "off"
            }
            delay(2000)
        }
    }
}
