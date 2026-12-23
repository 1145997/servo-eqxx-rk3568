package com.hexapod.pilot

import android.content.Context
import android.os.Bundle
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import com.hexapod.pilot.net.HexapodClient
import com.hexapod.pilot.net.LauncherClient
import kotlinx.coroutines.Dispatchers
import com.hexapod.pilot.pad.GamepadState
import com.hexapod.pilot.ui.ConnexionScreen
import com.hexapod.pilot.ui.PilotScreen
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Pilotage à distance de l'hexapod (PLAN_DEPORT_VIDEO étape 7).
 *
 * Même protocole que le client web (docs/PROTOCOL.md) ; ce que le web ne peut
 * pas faire et qui justifie cette appli : lire la DS4 NATIVEMENT (aucun
 * contexte sécurisé requis → pilotage en HTTP direct sur le réseau du robot,
 * sans données mobiles), y compris le clic touchpad (souris Android → bouton 17).
 */
/**
 * État de l'interface piloté par la manette. Modifié depuis dispatchKeyEvent
 * (thread UI) et lu par Compose — d'où des états Compose et non des champs
 * simples : une écriture doit provoquer un redessin.
 */
class PadUi {
    var menuOuvert by mutableStateOf(false)
    var onglet by mutableIntStateOf(0)
    var nbOnglets = 4

    /** Action en attente d'une touche (onglet MANETTE) : tant que ce n'est pas
     *  null, le prochain appui est CAPTURÉ au lieu d'agir. */
    var captureAction by mutableStateOf<String?>(null)
    /** Résultat d'une capture : (action, index de la touche). Le menu le
     *  consomme (envoi au robot) puis le remet à null. */
    var captureResultat by mutableStateOf<Pair<String, Int>?>(null)

    fun capturer(index: Int) {
        val action = captureAction ?: return
        captureAction = null
        captureResultat = action to index
    }
}

class MainActivity : ComponentActivity() {

    val pad = GamepadState()
    val padUi = PadUi()

    /** true = écran de pilotage (la manette va au robot) ; false = écran de
     *  configuration (la manette navigue dans l'interface). */
    @Volatile private var piloting = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // L'écran ne s'éteint jamais pendant le pilotage (équivalent Wake Lock)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        // Plein écran immersif : sans ça la barre de navigation Samsung reste
        // affichée en paysage et RECOUVRE le bord droit de l'interface
        // (constaté sur S21+ : bouton QUITTER à moitié mangé). Un swipe depuis
        // le bord fait réapparaître les barres temporairement.
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, window.decorView).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior =
                WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }

        // Présence manette : sondée toutes les secondes (une DS4 Bluetooth
        // peut arriver/partir à tout moment).
        lifecycleScope.launch {
            while (true) {
                pad.present = GamepadState.anyGamepadConnected()
                delay(1000)
            }
        }

        val prefs = getSharedPreferences("hexapod", Context.MODE_PRIVATE)

        setContent {
            var url by remember { mutableStateOf<String?>(null) }
            val scope = rememberCoroutineScope()
            piloting = url != null

            if (url == null) {
                // Défaut maison = adresse LAN directe. L'appli native n'a AUCUN
                // besoin de HTTPS (contrairement au navigateur, où le contexte
                // sécurisé conditionne la Gamepad API) : sur le wifi maison, le
                // direct évite de dépendre du VPN Tailscale actif sur le
                // téléphone. L'URL Tailscale reste saisissable pour piloter
                // depuis un autre réseau.
                ConnexionScreen(
                    urlHome = prefs.getString("url_home", "http://192.168.1.83:8080")!!,
                    urlField = prefs.getString("url_field", "http://10.42.0.1:8080")!!,
                    motDePasse = prefs.getString("password", "")!!,
                    onSave = { home, field, mdp ->
                        prefs.edit().putString("url_home", home)
                            .putString("url_field", field)
                            .putString("password", mdp).apply()
                    },
                    onConnect = { url = it },
                    onQuitApp = { finish() },
                )
            } else {
                val client = remember(url) {
                    HexapodClient(url!!, pad).apply {
                        // Repli vidéo persistant (PLAN_H264 étape 6) : posé
                        // AVANT start() (dans DisposableEffect) pour que
                        // videoLoop parte directement sur le bon flux.
                        videoMjpeg.value = prefs.getBoolean("video_mjpeg", false)
                    }
                }
                DisposableEffect(client) {
                    client.start(scope)
                    onDispose { client.stop() }
                }
                BackHandler {
                    if (padUi.menuOuvert) {
                        padUi.menuOuvert = false
                        pad.uiMode = false
                    } else url = null
                }
                PilotScreen(
                    client, padUi,
                    onVideoMjpeg = { mjpeg ->
                        prefs.edit().putBoolean("video_mjpeg", mjpeg).apply()
                        client.videoMjpeg.value = mjpeg
                    },
                    onSysteme = { quoi, repondre ->
                        val cible = if (quoi == "terrain")
                            prefs.getString("url_field", "")!! else url!!
                        val mdp = prefs.getString("password", "")!!
                        scope.launch(Dispatchers.IO) {
                            // « camera » et « stop » s'adressent au robot COURANT ;
                            // une bascule réseau vise l'adresse de destination.
                            val msg = when (quoi) {
                                "stop", "start" -> LauncherClient(url!!).post(quoi, mdp)
                                else -> LauncherClient(cible).post("net", mdp, quoi)
                            }
                            withContext(Dispatchers.Main) { repondre(msg) }
                        }
                    },
                    onQuit = { url = null },
                )
            }
        }
    }

    // ── Manette : interceptée au niveau activité, avant Compose ──

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val index = GamepadState.KEY_TO_INDEX[event.keyCode]
        if (index != null && GamepadState.isGamepadSource(event.source)) {
            // Écran de configuration : la manette pilote l'INTERFACE (les deux
            // mains restent sur le pad). Le D-pad part vers Compose, qui gère
            // déjà la navigation entre boutons ; Croix est traduite en
            // « valider » (Compose active un bouton sur DPAD_CENTER, pas sur
            // BUTTON_A). En pilotage, au contraire, tout est consommé et
            // envoyé au robot.
            // Capture d'une touche pour le remappage : elle passe AVANT tout le
            // reste, y compris Options — qui sert alors à annuler (la seule
            // touche qu'on ne peut pas assigner, elle ne peut donc que sortir).
            if (padUi.captureAction != null && event.action == KeyEvent.ACTION_DOWN &&
                event.repeatCount == 0) {
                if (event.keyCode == KeyEvent.KEYCODE_BUTTON_START) padUi.captureAction = null
                else padUi.capturer(index)
                return true
            }
            // Options : RÉSERVÉ à l'appli (ouvre/ferme le menu de réglages),
            // jamais transmis au robot — c'est la seule touche non remappable.
            if (event.keyCode == KeyEvent.KEYCODE_BUTTON_START) {
                if (piloting && event.action == KeyEvent.ACTION_DOWN &&
                    event.repeatCount == 0) {
                    padUi.menuOuvert = !padUi.menuOuvert
                    pad.uiMode = padUi.menuOuvert
                }
                return true
            }
            // Écran de configuration OU menu ouvert : la manette pilote
            // l'interface, pas le robot.
            if (!piloting || padUi.menuOuvert) {
                if (padUi.menuOuvert && event.action == KeyEvent.ACTION_DOWN) {
                    when (event.keyCode) {
                        // L1 / R1 changent d'onglet, comme dans un jeu.
                        KeyEvent.KEYCODE_BUTTON_L1 -> {
                            padUi.onglet =
                                (padUi.onglet + padUi.nbOnglets - 1) % padUi.nbOnglets
                            return true
                        }
                        KeyEvent.KEYCODE_BUTTON_R1 -> {
                            padUi.onglet = (padUi.onglet + 1) % padUi.nbOnglets
                            return true
                        }
                        // Rond ferme le menu (et ne quitte pas l'appli).
                        KeyEvent.KEYCODE_BUTTON_B -> {
                            padUi.menuOuvert = false
                            pad.uiMode = false
                            return true
                        }
                    }
                }
                if (event.keyCode == KeyEvent.KEYCODE_BUTTON_A) {
                    return super.dispatchKeyEvent(
                        KeyEvent(event.action, KeyEvent.KEYCODE_DPAD_CENTER))
                }
                return super.dispatchKeyEvent(event)
            }
            when (event.action) {
                KeyEvent.ACTION_DOWN -> if (event.repeatCount == 0) pad.setButton(index, true)
                KeyEvent.ACTION_UP -> pad.setButton(index, false)
            }
            return true   // consommé : pas de navigation de focus Compose
        }
        return super.dispatchKeyEvent(event)
    }

    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        if (GamepadState.isGamepadSource(event.source) &&
            event.actionMasked == MotionEvent.ACTION_MOVE) {
            if (padUi.captureAction != null) {
                capturerAuMouvement(event)
                return true
            }
            if (!piloting || padUi.menuOuvert) {
                naviguerAuStick(event)   // hors pilotage : le stick déplace le focus
                return true
            }
            pad.onJoystickMotion(event)
            return true
        }
        // Clic touchpad DS4 : la surface tactile est une SOURIS sous Android
        // (curseur + clic gauche). Le critère de l'étape 7 du plan.
        if (event.source and InputDevice.SOURCE_MOUSE == InputDevice.SOURCE_MOUSE) {
            if (padUi.captureAction != null &&
                event.actionMasked == MotionEvent.ACTION_BUTTON_PRESS) {
                padUi.capturer(17)
                return true
            }
            when (event.actionMasked) {
                MotionEvent.ACTION_BUTTON_PRESS -> { pad.setButton(17, true); return true }
                MotionEvent.ACTION_BUTTON_RELEASE -> { pad.setButton(17, false); return true }
            }
        }
        return super.dispatchGenericMotionEvent(event)
    }

    /**
     * Capture d'une direction de croix pendant un remappage : sur DS4 le D-pad
     * n'arrive pas en touches mais en deux axes « chapeau ». Sans ce chemin, il
     * serait le seul contrôle non remappable depuis l'appli.
     */
    private fun capturerAuMouvement(ev: MotionEvent) {
        val hx = ev.getAxisValue(MotionEvent.AXIS_HAT_X)
        val hy = ev.getAxisValue(MotionEvent.AXIS_HAT_Y)
        padUi.capturer(when {
            hy < -0.5f -> 12
            hy > 0.5f -> 13
            hx < -0.5f -> 14
            hx > 0.5f -> 15
            else -> return
        })
    }

    /** Direction du stick actuellement « tenue » (0 = relâché) — sert à
     *  n'émettre qu'UN déplacement par poussée, comme un cran de D-pad. */
    private var directionStick = 0

    /**
     * Stick gauche → déplacements de focus sur l'écran de configuration.
     * Compose ne navigue qu'avec les touches directionnelles ; les sticks
     * arrivent en événements de MOUVEMENT, donc invisibles pour lui. On les
     * transforme en appuis directionnels, avec hystérésis (0,6 pour partir,
     * 0,35 pour réarmer) : pousser et maintenir ne fait avancer que d'un cran.
     */
    private fun naviguerAuStick(ev: MotionEvent) {
        val x = ev.getAxisValue(MotionEvent.AXIS_X)
        val y = ev.getAxisValue(MotionEvent.AXIS_Y)
        val code = when {
            y < -0.6f -> KeyEvent.KEYCODE_DPAD_UP
            y > 0.6f -> KeyEvent.KEYCODE_DPAD_DOWN
            x < -0.6f -> KeyEvent.KEYCODE_DPAD_LEFT
            x > 0.6f -> KeyEvent.KEYCODE_DPAD_RIGHT
            else -> 0
        }
        if (code == 0) {
            if (kotlin.math.abs(x) < 0.35f && kotlin.math.abs(y) < 0.35f) directionStick = 0
            return
        }
        if (code == directionStick) return       // toujours poussé : rien de neuf
        directionStick = code
        super.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, code))
        super.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, code))
    }
}
