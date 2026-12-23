package com.hexapod.pilot.net

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import android.view.Surface

/**
 * Décodeur H.264 → Surface (PLAN_H264 étape 3).
 *
 * MediaCodec en mode ASYNCHRONE : les access units Annex-B du WS /video
 * entrent par feed() (thread OkHttp), chaque frame décodée est rendue sur la
 * Surface dès qu'elle existe (releaseOutputBuffer(render=true), aucun
 * pacing : la réactivité prime sur la fluidité de présentation — piège n°1
 * du plan). Les callbacks codec tournent sur un HandlerThread dédié, jamais
 * sur le thread UI.
 *
 * Pas de csd-0/csd-1 : le serveur ouvre chaque connexion par SPS/PPS + image
 * clé (contrat docs/PROTOCOL.md), le décodeur lit tout en bande. Une
 * instance = une connexion WS ; sur erreur codec, l'appelant referme tout et
 * se reconnecte (la tête de la nouvelle connexion refait un départ propre).
 *
 * Mesure (critère étape 3) : toutes les ~5 s, cadence et écarts inter-frames
 * (médiane / p95 / max) au logcat, tag HexaVideo — les mêmes métriques que
 * les relevés `avant-h264` du plan, comparables directement.
 */
class VideoH264(
    surface: Surface,
    private val onFrame: () -> Unit,          // signe de vie (health du client)
    private val onDims: (Int, Int) -> Unit,   // dimensions décodées (letterbox UI)
    private val onDead: () -> Unit,           // erreur codec : l'appelant recrée
) {
    companion object {
        private const val TAG = "HexaVideo"
        /** Garde-fou : le décodage matériel suit toujours 20 i/s, cette file
         *  ne se remplit jamais en marche normale. Si elle déborde quand
         *  même, même règle que le serveur : on jette TOUT et on repart à
         *  une image clé — jamais un trou partiel dans un codec à état. */
        private const val MAX_ATTENTE = 60
    }

    private val verrou = Object()
    private val libres = ArrayDeque<Int>()        // index d'input buffers dispo
    private val attente = ArrayDeque<ByteArray>() // AUs en attente d'un buffer
    private var attendCle = false                 // vrai après un débordement
    private var mort = false

    // Horodatages des frames rendues — touchés UNIQUEMENT par le thread codec.
    private val rendus = ArrayList<Long>()

    private val thread = HandlerThread("video-codec").apply { start() }

    private val codec: MediaCodec = MediaCodec.createDecoderByType(
        MediaFormat.MIMETYPE_VIDEO_AVC).apply {
        setCallback(object : MediaCodec.Callback() {
            override fun onInputBufferAvailable(c: MediaCodec, index: Int) {
                // `c` et non le champ `codec` : ce callback peut partir dès
                // start(), AVANT que la propriété soit assignée (le apply
                // n'a pas encore rendu la main).
                synchronized(verrou) {
                    if (mort) return
                    libres.addLast(index)
                    pomper(c)
                }
            }

            override fun onOutputBufferAvailable(c: MediaCodec, index: Int,
                                                 info: MediaCodec.BufferInfo) {
                try {
                    c.releaseOutputBuffer(index, true)   // rendu immédiat
                } catch (e: Exception) {
                    return                               // release() en cours
                }
                onFrame()
                stats()
            }

            override fun onOutputFormatChanged(c: MediaCodec, f: MediaFormat) {
                // Le crop fait foi : les décodeurs alignent souvent la hauteur
                // (360 → 368) et seul le rectangle croppé est affiché.
                val w = if (f.containsKey("crop-right"))
                    f.getInteger("crop-right") - f.getInteger("crop-left") + 1
                else f.getInteger(MediaFormat.KEY_WIDTH)
                val h = if (f.containsKey("crop-bottom"))
                    f.getInteger("crop-bottom") - f.getInteger("crop-top") + 1
                else f.getInteger(MediaFormat.KEY_HEIGHT)
                onDims(w, h)
            }

            override fun onError(c: MediaCodec, e: MediaCodec.CodecException) {
                Log.w(TAG, "codec en erreur : ${e.diagnosticInfo}")
                synchronized(verrou) { mort = true }
                onDead()
            }
        }, Handler(thread.looper))

        val fmt = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, 640, 360)
        if (Build.VERSION.SDK_INT >= 30 && codecInfo.getCapabilitiesForType(
                MediaFormat.MIMETYPE_VIDEO_AVC)
                .isFeatureSupported(
                    MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency)) {
            fmt.setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
        }
        configure(fmt, surface, null, 0)
        start()
    }

    /** Une access unit Annex-B reçue du WS. Appelé depuis le thread OkHttp. */
    fun feed(au: ByteArray) {
        synchronized(verrou) {
            if (mort) return
            if (attente.size >= MAX_ATTENTE) {
                attente.clear()
                attendCle = true
            }
            if (attendCle) {
                if (!contientIdr(au)) return
                attendCle = false
            }
            attente.addLast(au)
            pomper(codec)
        }
    }

    fun release() {
        synchronized(verrou) {
            mort = true
            libres.clear()
            attente.clear()
        }
        try { codec.stop() } catch (e: Exception) { }
        try { codec.release() } catch (e: Exception) { }
        thread.quitSafely()
    }

    /** Marie buffers libres et AUs en attente. Toujours appelé sous verrou.
     *  queueInputBuffer ne rappelle pas les callbacks en synchrone (ils sont
     *  postés sur le handler) : pas d'interblocage possible. */
    private fun pomper(c: MediaCodec) {
        while (libres.isNotEmpty() && attente.isNotEmpty()) {
            val index = libres.removeFirst()
            val au = attente.removeFirst()
            try {
                val buf = c.getInputBuffer(index) ?: continue
                buf.clear()
                buf.put(au)
                c.queueInputBuffer(index, 0, au.size,
                                   System.nanoTime() / 1000, 0)
            } catch (e: Exception) {
                return                               // release() en cours
            }
        }
    }

    /** Un NAL IDR (type 5) quelque part dans l'access unit ? */
    private fun contientIdr(au: ByteArray): Boolean {
        var i = 0
        while (i + 3 < au.size) {
            if (au[i] == 0.toByte() && au[i + 1] == 0.toByte()
                && au[i + 2] == 1.toByte()) {
                if ((au[i + 3].toInt() and 0x1F) == 5) return true
                i += 3
            } else {
                i++
            }
        }
        return false
    }

    private fun stats() {
        val now = SystemClock.elapsedRealtime()
        rendus.add(now)
        if (rendus.size < 2 || now - rendus[0] < 5000) return
        val ecarts = (1 until rendus.size).map { rendus[it] - rendus[it - 1] }.sorted()
        val fenetre = (now - rendus[0]) / 1000.0
        Log.i(TAG, "%.1f i/s, ecarts ms mediane=%d p95=%d max=%d".format(
            (rendus.size - 1) / fenetre,
            ecarts[ecarts.size / 2],
            ecarts[(ecarts.size - 1) * 95 / 100],
            ecarts.last()))
        rendus.clear()
        rendus.add(now)
    }
}
