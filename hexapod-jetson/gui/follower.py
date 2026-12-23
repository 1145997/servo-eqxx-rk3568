"""Suivi de cible : transforme les détections caméra en ordres de déplacement.

_Dernière mise à jour : 2026-08-16_

Le robot se déplace ICI de sa propre initiative (et non sur ordre direct de
l'utilisateur), donc deux principes gouvernent ce module :

  1. **Logique pure et sans effet de bord.** `Follower.compute()` ne fait que
     calculer : elle n'envoie rien, ne touche à aucun état matériel. Ce qui la
     rend testable hors robot — indispensable pour un comportement autonome.
  2. **L'homme-mort est ailleurs.** Ce module ne connaît pas la sécurité : c'est
     l'appelant qui décide d'envoyer ou non les commandes, tant que le bouton
     est maintenu. Un follower ne doit jamais pouvoir "s'auto-autoriser".

Deux modes :
  ORIENT  — le robot pivote seulement pour garder la cible au centre (sûr :
            il ne se déplace pas). C'est le mode à valider en premier.
  FOLLOW  — pivote ET avance/recule pour tenir une distance de consigne.

Estimation de distance : on n'a pas de profondeur (la stéréo n'est pas encore
calibrée), donc on utilise la **hauteur apparente** de la boîte rapportée à
l'image. C'est grossier mais suffisant pour tenir une distance, et robuste au
fait qu'une personne soit de profil (la largeur, elle, varie beaucoup).
"""

from dataclasses import dataclass
from enum import Enum, auto
from typing import Optional, Sequence


class FollowMode(Enum):
    ORIENT = auto()   # pivoter seulement (sûr)
    FOLLOW = auto()   # pivoter + avancer/reculer


# Cible par défaut : les personnes. (Le modèle COCO connaît 80 classes ;
# suivre "person" est le cas d'usage, mais la classe est paramétrable.)
DEFAULT_TARGET_CLASS = "person"

# Rotation
CENTER_DEADZONE = 0.08   # |erreur| en deçà → on ne tourne pas (évite l'oscillation)
ROTATE_GAIN = 1.2        # proportionnel : erreur 0.5 → 0.6 de commande
MAX_ROTATE = 0.7         # borne l'ordre envoyé au walk engine

# Distance (mode FOLLOW), en fraction de la hauteur d'image occupée par la cible
TARGET_HEIGHT_RATIO = 0.55   # consigne : la personne occupe ~55% de la hauteur
DISTANCE_DEADBAND = 0.10     # zone morte autour de la consigne (anti va-et-vient)
WALK_GAIN = 1.5
MAX_WALK = 0.6

# En dessous de ce score on ignore la détection (une cible douteuse ferait
# tourner le robot vers du bruit).
MIN_TARGET_SCORE = 0.45


@dataclass
class FollowCommand:
    """Ordres calculés. rotate/walk_y sont normalisés [-1, 1] comme le joystick."""
    rotate: float = 0.0        # >0 = tourner à droite
    walk_y: float = 0.0        # >0 = avancer
    has_target: bool = False
    target_label: str = ""
    target_score: float = 0.0
    error_x: float = 0.0       # écart horizontal normalisé (diagnostic/UI)
    height_ratio: float = 0.0  # taille apparente (diagnostic/UI)


class Follower:
    def __init__(self, mode: FollowMode = FollowMode.ORIENT,
                 target_class: str = DEFAULT_TARGET_CLASS):
        self.mode = mode
        self.target_class = target_class

    # ── Choix de la cible ──

    def select_target(self, detections: Sequence):
        """Cible retenue : la plus GRANDE boîte de la classe voulue.

        La plus grande = la plus proche : c'est la plus pertinente à suivre, et
        c'est un critère stable d'une image à l'autre (le score, lui, fluctue
        et ferait sauter la cible entre deux personnes)."""
        best, best_area = None, 0.0
        for d in detections:
            if d.label != self.target_class or d.score < MIN_TARGET_SCORE:
                continue
            area = max(0.0, d.x2 - d.x1) * max(0.0, d.y2 - d.y1)
            if area > best_area:
                best, best_area = d, area
        return best

    # ── Calcul des ordres ──

    def compute(self, detections: Sequence, frame_w: int, frame_h: int) -> FollowCommand:
        if frame_w <= 0 or frame_h <= 0:
            return FollowCommand()

        target = self.select_target(detections)
        if target is None:
            return FollowCommand()          # pas de cible → tout à zéro (le robot s'arrête)

        cx = (target.x1 + target.x2) / 2.0
        error_x = (cx - frame_w / 2.0) / (frame_w / 2.0)   # [-1, 1]
        error_x = max(-1.0, min(1.0, error_x))

        # Rotation : proportionnelle, zone morte au centre, bornée.
        # Signe : cible à droite (error_x > 0) → rotate > 0 → le robot tourne à
        # droite (convention validée sur robot, cf. CLAUDE.md "Routage du stick droit").
        rotate = 0.0
        if abs(error_x) > CENTER_DEADZONE:
            rotate = max(-MAX_ROTATE, min(MAX_ROTATE, ROTATE_GAIN * error_x))

        height_ratio = max(0.0, target.y2 - target.y1) / frame_h

        walk_y = 0.0
        if self.mode is FollowMode.FOLLOW:
            # Trop petite = trop loin → avancer ; trop grande = trop près → reculer.
            err_d = TARGET_HEIGHT_RATIO - height_ratio
            if abs(err_d) > DISTANCE_DEADBAND:
                # on retranche la zone morte pour éviter un saut de commande au
                # franchissement du seuil
                adj = err_d - (DISTANCE_DEADBAND if err_d > 0 else -DISTANCE_DEADBAND)
                walk_y = max(-MAX_WALK, min(MAX_WALK, WALK_GAIN * adj))

        return FollowCommand(
            rotate=rotate, walk_y=walk_y, has_target=True,
            target_label=target.label, target_score=target.score,
            error_x=error_x, height_ratio=height_ratio,
        )
