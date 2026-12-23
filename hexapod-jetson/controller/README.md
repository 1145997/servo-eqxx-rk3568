# Controleur DS4 — Cheatsheet

Lance le controller (DS4 deja pairee en BT) :

```bash
python3 controller/gamepad.py --device /dev/input/event9
```

(Ou sans `--device` -> auto-detection.)

## Mapping DS4

### Sticks (continu)

| Input          | Action                                  |
|----------------|-----------------------------------------|
| L-stick X      | walk lateral (gauche/droite)            |
| L-stick Y      | walk avant/arriere                      |
| R-stick X      | rotation corps (yaw)                    |
| R-stick Y      | inclinaison corps (pitch)               |

Stick au centre = `walkclear` / `setclear` envoye automatiquement.

### Gachettes

| Input  | Action                                                       |
|--------|--------------------------------------------------------------|
| R2     | maintenir = mode `race` ; relacher = retour mode precedent (utilise le bouton digital R2, pas la pression analogique) |
| L2     | (libre — reserve futur)                                      |

### Boutons face

| Input          | Action       |
|----------------|--------------|
| X (Croix)      | `stand`      |
| O (Cercle)     | `sit`        |
| Triangle       | `home`       |
| Carre          | `bounce`     |

Note : sur ce driver hid-sony (kernel Tegra 5.15), la mapping evdev est shifte par rapport aux DS4 modernes. X est sur `BTN_B` (305), Carre sur `BTN_A` (304), etc. Le JSON utilise les codes reels du driver, pas les noms generiques.

### Bumpers — cycle gait

| Input  | Action                          |
|--------|---------------------------------|
| L1     | gait precedent                  |
| R1     | gait suivant                    |

Ordre cycle : `tripod -> wave -> ripple -> wave-seq -> amble -> ripple-ext -> tripod`.

Si la marche est en cours quand tu cycles, le gait switch immediatement.

### D-pad — modes

| Input      | Action          |
|------------|-----------------|
| Haut       | mode `standard` |
| Bas        | mode `quad`     |
| Gauche     | mode `block`    |
| Droite     | mode `offroad`  |

Pas de bind D-pad pour `custom` (place limitee — ajouter via JSON si besoin).

### Boutons speciaux

| Input          | Action                          |
|----------------|---------------------------------|
| Share          | `torque` (toggle)               |
| Options        | `beep`                          |
| PS (logo)      | quit du controller (Ctrl-C eq.) |
| L3 / R3        | (libre — reserve futur)         |
| Touchpad click | (libre — reserve futur)         |

## Fichiers

- `controller/gamepad.py` — script principal (etat local : gait courant, mode courant, race active).
- `controller/gamepad_mapping.json` — mapping declaratif evdev -> action. Editable a chaud (relance gamepad.py).

## Re-mapping rapide

Edite `gamepad_mapping.json` : chaque entree a `code` (nom evdev p.ex. `BTN_SOUTH`) et `action` (la commande TCP a envoyer, ou un mot-cle `gait_prev`/`gait_next`/`mode:<x>`/`quit`).

Pour trouver le bon code d'un bouton : lance `python3 -m evdev.evtest /dev/input/event9` et appuie sur le bouton.
