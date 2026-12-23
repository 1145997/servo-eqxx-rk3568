package com.hexapod.pilot.pad

import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import kotlin.math.abs
import kotlin.math.max

/**
 * État manette au format "standard mapping" W3C — les MÊMES index que le
 * client web (docs/PROTOCOL.md). Le pont Jetson (gui/gamepad_net.py) convertit
 * déjà ce format en événements evdev : rien à changer côté robot.
 *
 * Alimenté par les dispatch* de MainActivity (thread UI), lu par InputChannel
 * (coroutine 50 Hz) — champs volatils/synchronisés au niveau tableau, la
 * granularité d'un instantané n'exige pas mieux (état complet renvoyé 50×/s,
 * un instantané légèrement mixte est corrigé 20 ms plus tard).
 */
class GamepadState {

    /** axes[0..3] = stick G x/y, stick D x/y — [-1, 1] */
    val axes = FloatArray(4)

    /** buttons[i] = [pressed 0/1, value 0..1] aux index standard ;
     *  17 = clic touchpad DS4 (la surface devient une souris sous Android). */
    val buttons = Array(18) { floatArrayOf(0f, 0f) }

    @Volatile var present = false      // une manette est-elle connectée ?

    fun setButton(index: Int, pressed: Boolean, value: Float = if (pressed) 1f else 0f) {
        if (index !in buttons.indices) return
        buttons[index][0] = if (pressed) 1f else 0f
        buttons[index][1] = value
    }

    /** true = la manette pilote l'INTERFACE (menu ouvert) : on continue
     *  d'envoyer des instantanés — sinon le failsafe couperait le pilote —
     *  mais NEUTRES, pour que le robot s'arrête pendant qu'on règle. */
    @Volatile var uiMode = false

    /** Instantané JSON du protocole /input : {seq, axes, buttons}. */
    fun toJson(seq: Long): String {
        if (uiMode) return neutreJson(seq)
        val sb = StringBuilder(220)
        sb.append("{\"seq\":").append(seq).append(",\"axes\":[")
        for (i in axes.indices) {
            if (i > 0) sb.append(',')
            sb.append(round3(axes[i]))
        }
        sb.append("],\"buttons\":[")
        for (i in buttons.indices) {
            if (i > 0) sb.append(',')
            sb.append('[').append(if (buttons[i][0] > 0f) 1 else 0)
                .append(',').append(round3(buttons[i][1])).append(']')
        }
        sb.append("]}")
        return sb.toString()
    }

    /** Instantané tout à zéro : sticks centrés, aucun bouton. */
    private fun neutreJson(seq: Long): String {
        val sb = StringBuilder(200)
        sb.append("{\"seq\":").append(seq).append(",\"axes\":[0,0,0,0],\"buttons\":[")
        for (i in buttons.indices) {
            if (i > 0) sb.append(',')
            sb.append("[0,0]")
        }
        sb.append("]}")
        return sb.toString()
    }

    private fun round3(v: Float): String {
        val r = (v * 1000).toInt() / 1000.0
        return if (r == r.toLong().toDouble()) r.toLong().toString() else r.toString()
    }

    /** Applique un MotionEvent joystick (sticks, gâchettes, D-pad). */
    fun onJoystickMotion(ev: MotionEvent) {
        axes[0] = dz(ev.getAxisValue(MotionEvent.AXIS_X))
        axes[1] = dz(ev.getAxisValue(MotionEvent.AXIS_Y))
        // Stick droit DS4 sous Android : AXIS_Z / AXIS_RZ
        axes[2] = dz(ev.getAxisValue(MotionEvent.AXIS_Z))
        axes[3] = dz(ev.getAxisValue(MotionEvent.AXIS_RZ))

        // Gâchettes analogiques (le nom d'axe dépend du firmware : les deux
        // conventions coexistent, on prend le max). Les fronts KEYCODE_BUTTON_L2/R2
        // arrivent aussi par dispatchKeyEvent — les deux écritures convergent.
        val l2 = max(ev.getAxisValue(MotionEvent.AXIS_LTRIGGER),
                     ev.getAxisValue(MotionEvent.AXIS_BRAKE))
        val r2 = max(ev.getAxisValue(MotionEvent.AXIS_RTRIGGER),
                     ev.getAxisValue(MotionEvent.AXIS_GAS))
        setButton(6, l2 > 0.5f, l2)
        setButton(7, r2 > 0.5f, r2)

        // D-pad : axes HAT → boutons 12-15 (comme la Gamepad API)
        val hx = ev.getAxisValue(MotionEvent.AXIS_HAT_X)
        val hy = ev.getAxisValue(MotionEvent.AXIS_HAT_Y)
        setButton(12, hy < -0.5f)
        setButton(13, hy > 0.5f)
        setButton(14, hx < -0.5f)
        setButton(15, hx > 0.5f)
    }

    private fun dz(v: Float) = if (abs(v) < 0.04f) 0f else v  // bruit capteur seul
                                                              // (les vraies deadzones restent sur la Jetson)

    companion object {
        /** KeyEvent Android → index standard. Android nomme la DS4 comme la
         *  Gamepad API : Croix=A(0), Rond=B(1), Carré=X(2), Triangle=Y(3). */
        val KEY_TO_INDEX = mapOf(
            KeyEvent.KEYCODE_BUTTON_A to 0,
            KeyEvent.KEYCODE_BUTTON_B to 1,
            KeyEvent.KEYCODE_BUTTON_X to 2,
            KeyEvent.KEYCODE_BUTTON_Y to 3,
            KeyEvent.KEYCODE_BUTTON_L1 to 4,
            KeyEvent.KEYCODE_BUTTON_R1 to 5,
            KeyEvent.KEYCODE_BUTTON_L2 to 6,
            KeyEvent.KEYCODE_BUTTON_R2 to 7,
            KeyEvent.KEYCODE_BUTTON_SELECT to 8,
            KeyEvent.KEYCODE_BUTTON_START to 9,
            KeyEvent.KEYCODE_BUTTON_THUMBL to 10,
            KeyEvent.KEYCODE_BUTTON_THUMBR to 11,
            KeyEvent.KEYCODE_DPAD_UP to 12,
            KeyEvent.KEYCODE_DPAD_DOWN to 13,
            KeyEvent.KEYCODE_DPAD_LEFT to 14,
            KeyEvent.KEYCODE_DPAD_RIGHT to 15,
            KeyEvent.KEYCODE_BUTTON_MODE to 16,
        )

        fun isGamepadSource(source: Int): Boolean =
            source and InputDevice.SOURCE_GAMEPAD == InputDevice.SOURCE_GAMEPAD ||
            source and InputDevice.SOURCE_JOYSTICK == InputDevice.SOURCE_JOYSTICK

        /** Une manette physique est-elle présente ? */
        fun anyGamepadConnected(): Boolean =
            InputDevice.getDeviceIds().any { id ->
                InputDevice.getDevice(id)?.let { isGamepadSource(it.sources) } == true
            }
    }
}
