"""Statistiques d'écarts inter-images, partagées par les clients de mesure
(PLAN_H264 étape 5).

Les MÊMES métriques que les relevés `avant-h264` — cadence, écart médian,
95e centile, max, accrocs > 150 ms par minute — pour que les chiffres soient
directement comparables entre MJPEG, H.264 PC et logcat Android.
"""


def bilan_ecarts(horodatages: list[float]) -> str:
    """Bilan lisible d'une liste d'horodatages d'images (time.monotonic)."""
    if len(horodatages) < 2:
        return "pas assez d'images pour un bilan"
    ecarts = sorted((b - a) * 1000.0
                    for a, b in zip(horodatages, horodatages[1:]))
    duree = horodatages[-1] - horodatages[0]
    accrocs = sum(1 for e in ecarts if e > 150.0)
    return (f"{(len(horodatages) - 1) / duree:.1f} i/s sur {duree:.0f} s — "
            f"écarts ms : médiane {ecarts[len(ecarts) // 2]:.0f}, "
            f"p95 {ecarts[(len(ecarts) - 1) * 95 // 100]:.0f}, "
            f"max {ecarts[-1]:.0f} — "
            f"accrocs > 150 ms : {accrocs} ({accrocs * 60 / duree:.1f}/min)")
