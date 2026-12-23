package com.hexapod.pilot.net

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** État du système renvoyé par le lanceur (scripts/launcher.py). */
data class LauncherStatus(
    val running: Boolean = false,
    val wifi: String = "",
    val fieldProfile: String = "",
    val fieldIp: String = "",
    /** Résultat réel de la dernière bascule réseau (le POST répond avant de
     *  savoir : il doit partir avant que le réseau ne soit coupé). */
    val netMsg: String = "",
    val netBusy: Boolean = false,
    val reachable: Boolean = false,
)

/**
 * Client du lanceur (port 8081) : démarrer/arrêter le système et basculer le
 * réseau maison/terrain SANS ouvrir de navigateur — sur le téléphone, tout
 * doit se faire dans l'appli (le web reste le chemin du PC).
 *
 * L'URL est dérivée de celle du pilotage : même hôte, port 8081 en direct ;
 * en HTTPS Tailscale, le lanceur est monté sous /launch.
 */
class LauncherClient(pilotUrl: String) {

    val base: String = derive(pilotUrl)

    private val http = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(8, TimeUnit.SECONDS)
        .build()

    private val json = "application/json".toMediaType()

    fun status(): LauncherStatus = try {
        http.newCall(Request.Builder().url("$base/status").build()).execute().use { r ->
            val o = JSONObject(r.body!!.string())
            LauncherStatus(
                running = o.optBoolean("running"),
                wifi = o.optString("wifi", ""),
                fieldProfile = o.optString("field_profile", ""),
                fieldIp = o.optString("ip", ""),
                netMsg = o.optString("net", ""),
                netBusy = o.optBoolean("net_busy", false),
                reachable = true,
            )
        }
    } catch (e: Exception) {
        LauncherStatus()          // lanceur injoignable (mauvais réseau, éteint)
    }

    /** POST /start | /stop | /net. Retourne le message affichable. */
    fun post(path: String, password: String, mode: String? = null): String = try {
        val body = JSONObject().put("password", password)
        if (mode != null) body.put("mode", mode)
        http.newCall(
            Request.Builder().url("$base/$path")
                .post(body.toString().toRequestBody(json)).build()
        ).execute().use { r ->
            val o = runCatching { JSONObject(r.body!!.string()) }.getOrNull()
            o?.optString("message")?.ifEmpty { null }
                ?: o?.optString("error")?.ifEmpty { null }
                ?: "HTTP ${r.code}"
        }
    } catch (e: Exception) {
        // Une bascule réseau coupe la connexion qui porte la requête : ce
        // n'est pas un échec, c'est le signe que l'ordre est parti.
        if (path == "net") "bascule lancée — rejoins l'autre réseau" else "injoignable"
    }

    private companion object {
        fun derive(pilotUrl: String): String {
            val u = pilotUrl.trimEnd('/')
            return if (u.startsWith("https://")) "$u/launch"
                   else u.replace(Regex(":\\d+$"), "") + ":8081"
        }
    }
}
