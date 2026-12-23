"""Tests du suivi de cible (logique pure, sans robot ni caméra).

Le follower fait bouger le robot tout seul : son comportement doit être vérifié
hors matériel, y compris les cas où il doit NE RIEN faire (pas de cible, cible
douteuse, cible centrée).

Lancement : python3 tests/test_follower.py
"""

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gui.follower import (Follower, FollowMode, CENTER_DEADZONE, MAX_ROTATE,
                          TARGET_HEIGHT_RATIO, DISTANCE_DEADBAND, MIN_TARGET_SCORE)

W, H = 640, 360


@dataclass
class Det:
    x1: float; y1: float; x2: float; y2: float
    label: str = "person"; score: float = 0.9
    cls_id: int = 0


def require(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def box(cx, h_ratio=0.5, w=80, **kw):
    """Boîte centrée en cx, de hauteur h_ratio * H."""
    bh = h_ratio * H
    return Det(cx - w / 2, (H - bh) / 2, cx + w / 2, (H + bh) / 2, **kw)


def test_no_target():
    f = Follower()
    for dets in ([], [box(320, label="chair")], [box(320, score=MIN_TARGET_SCORE - 0.1)]):
        c = f.compute(dets, W, H)
        require(not c.has_target, "aucune cible valide attendue")
        require(c.rotate == 0.0 and c.walk_y == 0.0, "sans cible, aucun ordre")
    print("  aucune cible -> robot immobile OK")


def test_centered_target_does_not_rotate():
    f = Follower()
    c = f.compute([box(W / 2)], W, H)
    require(c.has_target, "cible attendue")
    require(c.rotate == 0.0, "cible centrée -> pas de rotation")
    print("  cible centrée -> pas de rotation OK")


def test_rotation_direction_and_bounds():
    f = Follower()
    right = f.compute([box(W * 0.9)], W, H)
    left = f.compute([box(W * 0.1)], W, H)
    require(right.rotate > 0, "cible à droite -> rotation positive (droite)")
    require(left.rotate < 0, "cible à gauche -> rotation négative (gauche)")
    require(abs(right.rotate) <= MAX_ROTATE + 1e-9, "rotation bornée")
    require(abs(left.rotate) <= MAX_ROTATE + 1e-9, "rotation bornée")
    # proportionnalité : plus décentré = plus fort
    near = f.compute([box(W * 0.6)], W, H)
    require(abs(near.rotate) < abs(right.rotate), "commande proportionnelle à l'écart")
    print("  sens + bornes + proportionnalité de la rotation OK")


def test_deadzone():
    f = Follower()
    # juste dans la zone morte
    cx = W / 2 + (CENTER_DEADZONE * 0.5) * (W / 2)
    require(f.compute([box(cx)], W, H).rotate == 0.0, "zone morte respectée")
    # juste au-delà
    cx = W / 2 + (CENTER_DEADZONE * 2.0) * (W / 2)
    require(f.compute([box(cx)], W, H).rotate != 0.0, "au-delà de la zone morte -> rotation")
    print("  zone morte centrale OK")


def test_orient_mode_never_walks():
    """Mode ORIENT : le robot ne doit JAMAIS avancer, même cible loin/proche."""
    f = Follower(mode=FollowMode.ORIENT)
    for hr in (0.1, 0.3, 0.55, 0.9):
        c = f.compute([box(W * 0.8, h_ratio=hr)], W, H)
        require(c.walk_y == 0.0, f"ORIENT ne doit pas avancer (h_ratio={hr})")
    print("  mode ORIENT -> aucun déplacement OK")


def test_follow_mode_distance():
    f = Follower(mode=FollowMode.FOLLOW)
    far = f.compute([box(W / 2, h_ratio=TARGET_HEIGHT_RATIO - 3 * DISTANCE_DEADBAND)], W, H)
    close = f.compute([box(W / 2, h_ratio=TARGET_HEIGHT_RATIO + 3 * DISTANCE_DEADBAND)], W, H)
    at = f.compute([box(W / 2, h_ratio=TARGET_HEIGHT_RATIO)], W, H)
    require(far.walk_y > 0, "cible loin (petite) -> avancer")
    require(close.walk_y < 0, "cible proche (grande) -> reculer")
    require(at.walk_y == 0.0, "à la bonne distance -> ne pas bouger")
    print("  mode FOLLOW : avancer/reculer/tenir la distance OK")


def test_largest_target_wins():
    """Deux personnes : on suit la plus grande (= la plus proche), pas la mieux notée."""
    small_high = box(W * 0.2, h_ratio=0.2, score=0.95)
    big_low = box(W * 0.8, h_ratio=0.6, score=0.60)
    c = Follower().compute([small_high, big_low], W, H)
    require(c.rotate > 0, "doit suivre la grande cible (à droite), pas la mieux notée")
    print("  sélection de la cible la plus proche OK")


if __name__ == "__main__":
    print("=== Test Follower ===")
    test_no_target()
    test_centered_target_does_not_rotate()
    test_rotation_direction_and_bounds()
    test_deadzone()
    test_orient_mode_never_walks()
    test_follow_mode_distance()
    test_largest_target_wins()
    print("=== Tous les tests Follower passent ===")
