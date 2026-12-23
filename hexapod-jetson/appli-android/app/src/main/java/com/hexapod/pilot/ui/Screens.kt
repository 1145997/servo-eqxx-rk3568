package com.hexapod.pilot.ui

import android.graphics.Paint
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.systemBars
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.Logout
import androidx.compose.material.icons.filled.PowerSettingsNew
import androidx.compose.material.icons.filled.Speed
import androidx.compose.material.icons.filled.SportsEsports
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Place
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.activity.compose.BackHandler
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import com.hexapod.pilot.net.HexapodClient
import com.hexapod.pilot.net.LauncherClient
import com.hexapod.pilot.net.LauncherStatus
import com.hexapod.pilot.net.Telemetry
import com.hexapod.pilot.net.Touche
import com.hexapod.pilot.PadUi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// Palette du projet (gui/theme.py / appli-web)
val ColBg = Color(0xFF0A1129)
val ColFrame = Color(0xFF060C18)
val ColPrimary = Color(0xFF00D4FF)
val ColGreen = Color(0xFF4EFF8F)
val ColRed = Color(0xFFFF4D6D)
val ColYellow = Color(0xFFFFD166)
// Teintes reprises de fit-tracker (designsystem/theme/Color.kt).
//
// Le VERT ne veut dire qu'UNE chose : « le système tourne ». Il servait aussi
// au réseau maison, ce qui mélangeait deux informations sans rapport.
//
// Réseau : bleu (dedans) contre orange (dehors). Deux tons par réseau — un
// foncé pour le REMPLISSAGE des boutons actifs (texte blanc par-dessus,
// convention fit-tracker), un plus clair pour le TEXTE et les contours,
// illisibles sinon sur le fond navy.
val ColMaison       = Color(0xFF245682)  // blueMedium    — remplissage
val ColMaisonTexte  = Color(0xFF7B9DD0)  // lightGrayBlue — texte/contour
val ColTerrain      = Color(0xFF9D5300)  // darkOrange    — remplissage
val ColTerrainTexte = Color(0xFFC4841F)  // orangeMedium  — texte/contour
// Action secondaire (mot de passe une fois enregistré) : firstBlue.
val ColSecondaire   = Color(0xFF153A6B)
// Arrêt : redMedium. Le redDark de fit-tracker (0xFF7A2E2C) serait trop
// sombre pour du TEXTE sur ce fond (contraste ~2,5:1).
val ColArret        = Color(0xFFB3403E)
val ColText = Color(0xFFD6E4FF)
val ColSubtext = Color(0xFF7A8BB5)

@Composable
fun ConnexionScreen(
    urlHome: String, urlField: String, motDePasse: String,
    onSave: (String, String, String) -> Unit,
    onConnect: (String) -> Unit,
    onQuitApp: () -> Unit,
) {
    var home by remember { mutableStateOf(urlHome) }
    var field by remember { mutableStateOf(urlField) }
    // Mot de passe MÉMORISÉ : sinon il faudrait ressortir le clavier logiciel
    // à chaque ouverture, or l'IME ne se navigue pas de façon fiable à la
    // manette. Tapé une fois au doigt, tout le reste se fait au pad.
    var password by remember { mutableStateOf(motDePasse) }
    var status by remember { mutableStateOf(LauncherStatus()) }
    var message by remember { mutableStateOf("") }
    // Retour IMMEDIAT au clic sur une bascule : le robot change de reseau, il
    // disparait donc quelques dizaines de secondes avant que l'appli ne le
    // retrouve. Sans ce mot d'attente, l'ecran restait muet et on croyait que
    // le bouton n'avait rien fait (constate).
    var attente by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()

    // Le lanceur est cherché sur les DEUX adresses (celle qui répond est la
    // bonne : on ne sait pas a priori de quel côté est le robot).
    suspend fun refresh() {
        val fromField = withContext(Dispatchers.IO) { LauncherClient(field).status() }
        status = if (fromField.reachable) fromField
                 else withContext(Dispatchers.IO) { LauncherClient(home).status() }
    }
    // Recherche BORNÉE (même règle que le client web) : tant qu'on a le
    // contact on rafraîchit toutes les 3 s ; sans contact on abandonne au bout
    // de 30 s plutôt que de marteler indéfiniment deux adresses mortes (chaque
    // essai infructueux coûte 2 délais de connexion). Le bouton relance.
    var cherche by remember { mutableStateOf(true) }
    var relance by remember { mutableIntStateOf(0) }
    LaunchedEffect(home, field, relance) {
        cherche = true
        val debut = System.currentTimeMillis()
        while (true) {
            refresh()
            if (!status.reachable && System.currentTimeMillis() - debut > 30_000) break
            delay(3000)
        }
        cherche = false
    }
    fun action(path: String, mode: String? = null) {
        if (mode != null) {
            attente = if (mode == "terrain")
                "le robot passe en point d'accès… il va disparaître un instant"
            else "retour sur le wifi maison… le robot va disparaître un instant"
        } else message = "…"
        scope.launch {
            val target = if (status.reachable &&
                             status.wifi == status.fieldProfile) field else home
            val reponse = withContext(Dispatchers.IO) {
                LauncherClient(target).post(path, password, mode)
            }
            // Pour une bascule, la réponse est forcément optimiste (elle part
            // avant l'exécution) : on n'affiche rien ici, le résultat réel
            // arrive par le /status suivant (status.netMsg). Pour start/stop
            // la réponse est authentique, on la garde.
            message = if (mode != null) "" else reponse
            // Une bascule change l'adresse du robot : on relance une recherche
            // complète (les deux côtés) plutôt qu'un simple rafraîchissement.
            relance++
        }
    }

    LaunchedEffect(status.netMsg) { if (status.netMsg.isNotEmpty()) attente = "" }

    val terrainActif = status.reachable && status.wifi == status.fieldProfile
    // Code couleur partagé par l'état réseau et sa ligne d'info.
    val couleurReseau = when {
        !status.reachable -> ColSubtext
        terrainActif -> ColTerrainTexte
        else -> ColMaisonTexte
    }

    // Paysage : deux panneaux côte à côte — SYSTÈME (allumer la machine,
    // choisir le réseau) et PILOTAGE (prendre les commandes). Empiler les six
    // boutons dans une colonne étroite gâchait la largeur et mélangeait les
    // deux intentions.
    // Navigation manette : ordre de focus EXPLICITE entre les boutons. Sans
    // lui, la navigation géométrique tombe sur les champs de texte et ouvre le
    // clavier logiciel (constaté) — or ces champs se remplissent au doigt, une
    // fois. Ici le D-pad ne visite que des boutons.
    val fActualiser = remember { FocusRequester() }
    val fDemarrer = remember { FocusRequester() }
    val fArreter = remember { FocusRequester() }
    val fNetMaison = remember { FocusRequester() }
    val fNetTerrain = remember { FocusRequester() }
    val fPiloteMaison = remember { FocusRequester() }
    val fPiloteTerrain = remember { FocusRequester() }
    val fMdp = remember { FocusRequester() }
    // Les champs d'adresse sont dans le chemin de navigation : on peut y
    // entrer (le clavier s'ouvre alors volontairement) et en ressortir par
    // haut/bas, comme pour les boutons.
    val fUrlMaison = remember { FocusRequester() }
    val fUrlTerrain = remember { FocusRequester() }
    // requestFocus() échoue tant que le nœud n'est pas attaché (la première
    // composition ne suffit pas) : on réessaie brièvement. Sans focus initial,
    // la première pression du D-pad repart de la navigation géométrique et
    // tombe sur le champ mot de passe → clavier logiciel (constaté).
    LaunchedEffect(Unit) {
        repeat(15) {
            if (runCatching { fActualiser.requestFocus() }.isSuccess) return@LaunchedEffect
            delay(100)
        }
    }
    // Un bouton DÉSACTIVÉ n'est pas focalisable : viser une cible désactivée
    // ferait retomber Compose sur la navigation géométrique, donc sur les
    // champs de texte. Les cibles suivent donc l'état réel.
    val peutDemarrer = status.reachable && !status.running
    val peutArreter = status.reachable && status.running
    val basHautMilieu = when {                 // rangée Démarrer / Arrêter
        peutDemarrer -> fDemarrer
        peutArreter -> fArreter
        else -> fActualiser
    }
    val basDepuisMilieu = if (status.reachable) fNetMaison else fPiloteMaison
    val basDepuisMilieuD = if (status.reachable) fNetTerrain else fPiloteTerrain

    // Retour (Rond sur la manette, geste systeme) : demander confirmation
    // plutot que de fermer l'appli sur une pression accidentelle — meme
    // comportement que fit-tracker.
    var confirmerSortie by remember { mutableStateOf(false) }
    var saisieMdp by remember { mutableStateOf(false) }
    if (saisieMdp) {
        val fChamp = remember { FocusRequester() }
        val fEnregistrer = remember { FocusRequester() }
        var saisi by remember { mutableStateOf(password) }
        LaunchedEffect(Unit) {
            repeat(15) {
                if (runCatching { fChamp.requestFocus() }.isSuccess) return@LaunchedEffect
                delay(100)
            }
        }
        val enregistrer = {
            password = saisi
            onSave(home, field, password)
            saisieMdp = false
        }
        AlertDialog(
            onDismissRequest = { saisieMdp = false },
            containerColor = ColFrame,
            title = { Text("Mot de passe du système", color = ColText, fontSize = 16.sp) },
            text = {
                OutlinedTextField(
                    value = saisi,
                    onValueChange = { saisi = it },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    // La touche OK du clavier enregistre : le clavier recouvre
                    // les boutons du dialogue, il faut pouvoir valider sans lui.
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { enregistrer() }),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedTextColor = ColText, unfocusedTextColor = ColText,
                        focusedBorderColor = ColPrimary, unfocusedBorderColor = ColSubtext,
                        cursorColor = ColPrimary,
                    ),
                    // Comme les champs de l'écran principal : un champ de
                    // texte consomme les directions, il faut lui reprendre
                    // haut/bas pour atteindre les boutons du dialogue.
                    modifier = Modifier.fillMaxWidth().focusRequester(fChamp)
                        .sortieDirections(fEnregistrer, fEnregistrer),
                )
            },
            confirmButton = {
                SmallBtn("Enregistrer",
                    Modifier.focusRequester(fEnregistrer).focusProperties { up = fChamp },
                    couleurActif = ColSecondaire, actif = true) { enregistrer() }
            },
            dismissButton = { SmallBtn("Annuler") { saisieMdp = false } },
        )
    }
    BackHandler(enabled = !confirmerSortie) { confirmerSortie = true }
    if (confirmerSortie) {
        val fAnnuler = remember { FocusRequester() }
        LaunchedEffect(Unit) {
            repeat(15) {
                if (runCatching { fAnnuler.requestFocus() }.isSuccess) return@LaunchedEffect
                delay(100)
            }
        }
        AlertDialog(
            onDismissRequest = { confirmerSortie = false },
            containerColor = ColFrame,
            title = { Text("Quitter l'application ?", color = ColText, fontSize = 16.sp) },
            text = {
                Text("Le robot continue de tourner : seule cette application se ferme.",
                     color = ColSubtext, fontSize = 13.sp)
            },
            confirmButton = {
                SmallBtn("Quitter", couleurActif = ColArret, actif = true) { onQuitApp() }
            },
            dismissButton = {
                SmallBtn("Annuler", Modifier.focusRequester(fAnnuler)) { confirmerSortie = false }
            },
        )
    }

    // Hauteur FIXE : les panneaux occupent l'écran moins les marges, et
    // l'espace libre est réparti ENTRE les groupes. Plus de mesure
    // intrinsèque (qui gonflait les colonnes à cause des textes libres) ni de
    // défilement : la page tient toujours dans un écran.
    Box(
        Modifier
            .fillMaxSize()
            .background(ColBg)
            // UNIQUEMENT l'encoche caméra, qui est statique. Ni le clavier
            // (il comprimait les colonnes), ni les barres système : celles-ci
            // réapparaissent avec le clavier, et leur encart décalait alors
            // toute la mise en page (constaté). En mode immersif elles sont
            // transitoires — autant les laisser passer PAR-DESSUS.
            .windowInsetsPadding(WindowInsets.displayCutout)
            .padding(14.dp),
        contentAlignment = Alignment.Center,
    ) {
        Row(
            Modifier.fillMaxHeight(),
            horizontalArrangement = Arrangement.spacedBy(14.dp),
        ) {

                // ── SYSTÈME ──
                Panel("Système", Modifier.width(400.dp).fillMaxHeight()) {
                    Row(verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                        modifier = Modifier.fillMaxWidth()) {
                        Text(
                            when {
                                status.reachable && status.running -> "EN MARCHE"
                                status.reachable -> "arrêté"
                                cherche -> "recherche…"
                                else -> "injoignable"
                            },
                            color = when {
                                !status.reachable && !cherche -> ColRed
                                status.running -> ColGreen
                                else -> ColSubtext
                            },
                            fontSize = 15.sp, letterSpacing = 1.sp,
                            // Une ligne, sans repli : dans une rangee a poids, la
                            // mesure intrinseque suppose sinon un texte replie sur
                            // plusieurs lignes et gonfle la hauteur de la colonne.
                            maxLines = 1, softWrap = false,
                            modifier = Modifier.weight(1f),
                        )
                        SmallBtn("Actualiser",
                            Modifier.focusRequester(fActualiser).focusProperties {
                                down = fMdp; right = fPiloteMaison
                            },
                            // Toujours actif : un bouton désactivé n'est pas
                            // focalisable, et comme il porte le focus initial,
                            // celui-ci retombait sur le champ mot de passe →
                            // clavier logiciel à l'ouverture (constaté).
                            // Le presser pendant une recherche la relance.
                            icon = Icons.Filled.Refresh) { relance++ }
                    }
                    // Mot de passe : un BOUTON, pas un champ toujours affiché.
                    // Un champ prend le focus et fait surgir le clavier dès
                    // qu'on navigue au pad ; ici la saisie est une action
                    // délibérée, et le mot de passe étant mémorisé, elle ne
                    // sert qu'une fois.
                    SmallBtn(
                        if (password.isEmpty()) "Mot de passe : à saisir"
                        else "Mot de passe : mémorisé",
                        Modifier.fillMaxWidth().focusRequester(fMdp).focusProperties {
                            up = fActualiser; down = basHautMilieu
                        },
                        icon = Icons.Filled.Lock,
                        // Cyan tant qu'il reste à saisir (appel à l'action),
                        // puis firstBlue une fois mémorisé : c'est fait, ça
                        // redevient une action secondaire.
                        couleurActif = ColSecondaire, couleurTexte = ColPrimary,
                        actif = password.isNotEmpty(),
                    ) { saisieMdp = true }
                    Spacer(Modifier.weight(1f))
                    SousTitre("Logiciel du robot")
                    Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                        SmallBtn("Démarrer",
                            Modifier.weight(1f).focusRequester(fDemarrer).focusProperties {
                                up = fMdp; down = basDepuisMilieu
                            },
                            icon = Icons.Filled.PlayArrow,
                            enabled = status.reachable && !status.running) { action("start") }
                        SmallBtn("Arrêter",
                            Modifier.weight(1f).focusRequester(fArreter).focusProperties {
                                up = fMdp; down = basDepuisMilieuD
                            },
                            icon = Icons.Filled.Close, couleurActif = ColArret,
                            enabled = status.reachable && status.running) { action("stop") }
                    }
                    Spacer(Modifier.weight(1f))
                    // Titre + réseau courant sur la MÊME ligne : l'info dit
                    // ce que les boutons du dessous commandent, et la place
                    // gagnée sert à la ligne d'état plus bas.
                    Row(verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
                        Text("RÉSEAU DU ROBOT", color = ColPrimary,
                             fontSize = 11.sp, letterSpacing = 1.5.sp,
                             maxLines = 1, softWrap = false,
                             modifier = Modifier.weight(1f))
                        Icon(
                            if (terrainActif) Icons.Filled.Place else Icons.Filled.Home,
                            contentDescription = null,
                            tint = couleurReseau,
                            modifier = Modifier.size(15.dp),
                        )
                        Spacer(Modifier.width(5.dp))
                        Text(
                            status.wifi.ifEmpty { "—" },
                            color = couleurReseau,
                            fontSize = 12.sp, fontFamily = FontFamily.Monospace,
                            maxLines = 1, softWrap = false,
                        )
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                        SmallBtn("Maison",
                            Modifier.weight(1f).focusRequester(fNetMaison).focusProperties {
                                up = basHautMilieu; right = fNetTerrain
                            },
                            icon = Icons.Filled.Home,
                            couleurActif = ColMaison, couleurTexte = ColMaisonTexte,
                            enabled = status.reachable,
                            actif = status.reachable && !terrainActif) { action("net", "maison") }
                        SmallBtn("Terrain",
                            Modifier.weight(1f).focusRequester(fNetTerrain).focusProperties {
                                up = basHautMilieu; left = fNetMaison; right = fPiloteTerrain
                            },
                            icon = Icons.Filled.Place,
                            couleurActif = ColTerrain, couleurTexte = ColTerrainTexte,
                            enabled = status.reachable, actif = terrainActif) { action("net", "terrain") }
                    }
                    // Zone d'info UNIQUE et de hauteur RESERVEE : le message du
                    // robot (resultat reel de la bascule) prime sur l'attente
                    // locale, elle-meme prioritaire sur la reponse start/stop.
                    // Hauteur fixe : sinon la colonne grandissait/retrecissait
                    // au gre des messages.
                    val diagnostic = !status.reachable && !cherche
                    val info = when {
                        status.netMsg.isNotEmpty() -> status.netMsg
                        attente.isNotEmpty() -> attente
                        diagnostic -> "robot introuvable : vérifie qu'il est allumé " +
                            "et démarré, et que ce téléphone est sur le même réseau " +
                            "(wifi maison, ou réseau « Hexapod » si le robot est en terrain)."
                        else -> message
                    }
                    // Collée aux boutons réseau : c'est eux qu'elle commente.
                    // Hauteur FIXE, pas "au moins" : la hauteur intrinsèque
                    // d'un texte est celle qu'il aurait à sa largeur minimale
                    // (un mot par ligne), donc démesurée. Elle gonflait le
                    // calcul de IntrinsicSize.Max et étirait les DEUX colonnes
                    // bien au-delà de leur contenu (mesuré à l'uiautomator).
                    Box(Modifier.fillMaxWidth().height(44.dp)) {
                        Text(
                            info,
                            color = when {
                                info.contains("impossible") || diagnostic -> ColRed
                                status.netBusy || attente.isNotEmpty() -> ColSubtext
                                info.contains("TERRAIN") -> ColTerrainTexte
                                info.contains("MAISON") -> ColMaisonTexte
                                else -> ColYellow
                            },
                            fontSize = 11.sp,
                        )
                    }
                }

                // ── PILOTAGE ──
                Panel("Pilotage", Modifier.width(440.dp).fillMaxHeight()) {
                    UrlField("Maison (wifi maison)", home, fActualiser, fPiloteMaison,
                             fUrlMaison) {
                        home = it; onSave(home, field, password) }
                    SmallBtn("PILOTER — MAISON",
                        Modifier.fillMaxWidth().focusRequester(fPiloteMaison).focusProperties {
                            left = fActualiser; up = fUrlMaison; down = fUrlTerrain
                        },
                        icon = Icons.Filled.Home,
                        couleurActif = ColMaison, couleurTexte = ColMaisonTexte,
                        actif = status.reachable && !terrainActif) { onConnect(home) }

                    Spacer(Modifier.weight(1f))
                    UrlField("Terrain (le robot fait point d'accès)", field, fPiloteMaison,
                             fPiloteTerrain, fUrlTerrain) {
                        field = it; onSave(home, field, password) }
                    SmallBtn("PILOTER — TERRAIN",
                        Modifier.fillMaxWidth().focusRequester(fPiloteTerrain).focusProperties {
                            left = if (status.reachable) fNetTerrain else fActualiser
                            up = fUrlTerrain
                        },
                        icon = Icons.Filled.Place,
                        couleurActif = ColTerrain, couleurTexte = ColTerrainTexte,
                        actif = terrainActif) { onConnect(field) }

                    // Hauteur fixe (même raison que la zone d'info) : sinon
                    // ce texte gonfle la hauteur intrinsèque de la colonne.
                    Box(Modifier.fillMaxWidth().height(44.dp)) {
                        Text(
                            "Le bouton plein correspond au réseau où se trouve le robot. En terrain, "
                        + "c'est LUI le point d'accès : connecte ce téléphone au réseau "
                        + "« Hexapod », adresse fixe 10.42.0.1.",
                            color = ColSubtext, fontSize = 11.sp,
                        )
                    }
                }
        }
    }
}

/** Titre de section dans un panneau (au-dessus d'une rangée de boutons). */
@Composable
private fun SousTitre(texte: String) {
    Text(
        texte.uppercase(), color = ColPrimary, fontSize = 11.sp, letterSpacing = 1.5.sp,
        maxLines = 1, softWrap = false,
        modifier = Modifier.padding(top = 6.dp),
    )
}

/** Cadre titré, comme les QGroupBox de la GUI. */
@Composable
private fun Panel(title: String, modifier: Modifier = Modifier,
                  content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier
            .background(ColFrame, RoundedCornerShape(16.dp))
            .border(1.dp, ColPrimary, RoundedCornerShape(16.dp))
            .padding(18.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            title.uppercase(), color = ColPrimary, fontSize = 12.sp, letterSpacing = 2.sp,
            textAlign = TextAlign.Center, maxLines = 1, softWrap = false,
            modifier = Modifier.fillMaxWidth(),
        )
        content()
    }
}

/** Bouton du panneau — structure reprise du design system de fit-tracker
 *  (`ActionIconWithTextButton`) : Box cliquable, coins 8 dp, icône puis 8 dp
 *  puis texte 14 sp, rempli ou en simple bordure. La palette reste celle
 *  d'Hexapod, qui fait le lien visuel avec la GUI du robot.
 *  L'anneau de focus (jaune, épais) montre où pointe la manette. */
@Composable
private fun SmallBtn(
    text: String, modifier: Modifier = Modifier,
    icon: ImageVector? = null, couleurActif: Color = ColPrimary,
    couleurTexte: Color = couleurActif,
    enabled: Boolean = true, actif: Boolean = false,
    /** Version réduite, pour les bandes latérales du HUD. */
    compact: Boolean = false,
    onClick: () -> Unit,
) {
    var focus by remember { mutableStateOf(false) }
    val forme = RoundedCornerShape(8.dp)
    // Rempli : fond = couleurActif (teinte foncée) + texte BLANC, comme les
    // boutons primaires de fit-tracker. Contour : trait et texte = couleurTexte.
    val couleur = when {
        !enabled -> ColSubtext
        actif -> couleurActif
        else -> couleurTexte
    }
    val devant = if (actif) Color.White else couleur
    Box(
        modifier = modifier
            .clip(forme)
            .background(if (actif) couleur else Color.Transparent, forme)
            .border(if (focus) 2.dp else 1.dp, if (focus) ColYellow else couleur, forme)
            .onFocusChanged { focus = it.isFocused }
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = if (compact) 5.dp else 12.dp,
                     vertical = if (compact) 6.dp else 10.dp),
        contentAlignment = Alignment.Center,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (icon != null) {
                Icon(icon, contentDescription = null, tint = devant,
                     modifier = Modifier.size(if (compact) 13.dp else 18.dp))
                Spacer(Modifier.width(if (compact) 4.dp else 8.dp))
            }
            Text(text, color = devant, fontSize = if (compact) 10.sp else 14.sp,
                 maxLines = 1, softWrap = false)
        }
    }
}

@Composable
private fun UrlField(label: String, value: String,
                     haut: FocusRequester? = null, bas: FocusRequester? = null,
                     ancre: FocusRequester? = null,
                     onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label, color = ColSubtext) },
        singleLine = true,
        colors = OutlinedTextFieldDefaults.colors(
            focusedTextColor = ColText, unfocusedTextColor = ColText,
            focusedBorderColor = ColPrimary, unfocusedBorderColor = ColSubtext,
            cursorColor = ColPrimary,
        ),
        modifier = Modifier.fillMaxWidth()
            .then(if (ancre != null) Modifier.focusRequester(ancre) else Modifier)
            .sortieDirections(haut, bas),
    )
}

/** Rend haut/bas aux boutons depuis un champ de texte (qui, sinon, consomme
 *  les directions pour deplacer son curseur et piege le focus). */
private fun Modifier.sortieDirections(haut: FocusRequester?, bas: FocusRequester?): Modifier =
    this.onPreviewKeyEvent { e ->
        if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
        when (e.key) {
            Key.DirectionUp -> haut?.let { runCatching { it.requestFocus() }.isSuccess } ?: false
            Key.DirectionDown -> bas?.let { runCatching { it.requestFocus() }.isSuccess } ?: false
            else -> false
        }
    }

@Composable
fun PilotScreen(
    client: HexapodClient,
    padUi: PadUi,
    onSysteme: (String, (String) -> Unit) -> Unit,
    onVideoMjpeg: (Boolean) -> Unit,
    onQuit: () -> Unit,
) {
    val frame by client.frame.collectAsState()
    val videoDims by client.videoDims.collectAsState()
    val videoMjpeg by client.videoMjpeg.collectAsState()
    val telemetry by client.telemetry.collectAsState()
    val detections by client.detections.collectAsState()
    val health by client.health.collectAsState()
    val inputStatus by client.inputStatus.collectAsState()
    val derniereAction by client.lastAction.collectAsState()
    // Réglages d'affichage (menu Options → onglet AFFICHAGE).
    var afficherDetections by remember { mutableStateOf(true) }
    var afficherHud by remember { mutableStateOf(true) }

  Box(
      Modifier
          .fillMaxSize()
          .background(ColBg)
          .windowInsetsPadding(WindowInsets.systemBars.union(WindowInsets.displayCutout))
  ) {
    // L'écran est plus allongé que la vidéo : à hauteur pleine il reste une
    // marge de chaque côté, et c'est elle qui porte le HUD. Sa largeur est
    // CALCULÉE (et non fixée) — une bande trop large rognerait la vidéo en
    // largeur, donc en hauteur (constaté). Bornée pour rester lisible et ne
    // pas devenir absurde sur un écran de proportions différentes.
    BoxWithConstraints(Modifier.fillMaxSize()) {
    val ratio = videoDims.first.toFloat() / videoDims.second.toFloat()
    val bande = ((maxWidth - maxHeight * ratio) / 2).coerceIn(58.dp, 110.dp)
    Row(
        Modifier.fillMaxSize(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // ── Bande gauche : état du robot ──
        if (afficherHud) BandeHud(bande) {
            Voyant(health == "ok")
            Spacer(Modifier.height(10.dp))
            val v = telemetry.v
            Mesure(
                Icons.Filled.Bolt,
                if (v != null) "%.2f".format(v) else "--.-", "V",
                when {
                    v == null -> ColSubtext
                    v <= 6.0 -> ColRed          // seuils CLAUDE.md
                    v <= 6.4 -> ColYellow
                    else -> ColGreen
                },
            )
            val i = telemetry.i
            Mesure(
                Icons.Filled.Speed,
                if (i != null) "%.2f".format(i) else "--.-", "A",
                when {
                    i == null -> ColSubtext
                    i >= 10 -> ColRed
                    i >= 8 -> ColYellow
                    else -> ColText
                },
            )
            Trait()
            Etiquette("MODE", telemetry.mode.ifEmpty { "---" })
            Etiquette("GAIT", HexapodClient.GAIT_LABELS[telemetry.gait]
                ?: telemetry.gait.ifEmpty { "---" })
        }

        // ── Vidéo (toute la hauteur) ──
        Box(
            Modifier.weight(1f).fillMaxHeight().background(Color.Black),
            contentAlignment = Alignment.Center,
        ) {
            // Vidéo H.264 : le décodeur rend directement sur cette Surface
            // (PLAN_H264 étape 3). La SurfaceView est dimensionnée au ratio
            // EXACT du flux — le codec étire son image à la taille de la
            // surface, c'est donc la surface qui fait le ContentScale.Fit,
            // le Box noir fournit le letterbox. key(client) : une nouvelle
            // connexion doit recréer la vue, sinon les callbacks de surface
            // resteraient câblés sur l'ancien client. En repli MJPEG (étape
            // 6) la vue est retirée : sa destruction libère le décodeur
            // (attachVideoSurface(null)) et rien ne traîne sous l'image.
            if (!videoMjpeg) key(client) {
                AndroidView(
                    factory = { ctx ->
                        SurfaceView(ctx).apply {
                            holder.addCallback(object : SurfaceHolder.Callback {
                                override fun surfaceCreated(h: SurfaceHolder) {
                                    client.attachVideoSurface(h.surface)
                                }
                                override fun surfaceChanged(h: SurfaceHolder,
                                                            format: Int,
                                                            w: Int, hh: Int) { }
                                override fun surfaceDestroyed(h: SurfaceHolder) {
                                    client.attachVideoSurface(null)
                                }
                            })
                        }
                    },
                    modifier = Modifier.aspectRatio(ratio),
                )
            }

            // Repli MJPEG (étape 6) : `frame` n'est alimentée (et l'image
            // affichée) que quand videoMjpeg est actif — nettoyée par le
            // client à la bascule inverse.
            frame?.let {
                Image(
                    bitmap = it.asImageBitmap(),
                    contentDescription = null,
                    contentScale = ContentScale.Fit,
                    modifier = Modifier.fillMaxSize(),
                )
            }

            // Incrustations : boîtes YOLO (coordonnées normalisées → rectangle
            // réellement affiché, letterbox compris — la SurfaceView au ratio
            // du flux occupe exactement ce rectangle).
            if (afficherDetections && detections.isNotEmpty()) {
                val fw = videoDims.first.toFloat()
                val fh = videoDims.second.toFloat()
                Canvas(Modifier.fillMaxSize()) {
                    val scale = minOf(size.width / fw, size.height / fh)
                    val w = fw * scale
                    val h = fh * scale
                    val ox = (size.width - w) / 2f
                    val oy = (size.height - h) / 2f
                    val labelPaint = Paint().apply {
                        color = 0xFF4EFF8F.toInt()
                        textSize = 13.dp.toPx()
                        isAntiAlias = true
                    }
                    val bgPaint = Paint().apply { color = 0xAB000000.toInt() }
                    for (d in detections) {
                        val x = ox + (d.x * w).toFloat()
                        val y = oy + (d.y * h).toFloat()
                        val bw = (d.w * w).toFloat()
                        val bh = (d.h * h).toFloat()
                        drawRect(ColGreen, Offset(x, y), Size(bw, bh), style = Stroke(2.dp.toPx()))
                        val label = "${d.cls} ${(d.score * 100).toInt()}%"
                        val th = labelPaint.textSize + 6.dp.toPx()
                        val ty = if (y - th > oy) y - th else y
                        drawContext.canvas.nativeCanvas.apply {
                            drawRect(x, ty, x + labelPaint.measureText(label) + 12, ty + th, bgPaint)
                            drawText(label, x + 6, ty + labelPaint.textSize, labelPaint)
                        }
                    }
                }
            }

            // Action manette, en surimpression en bas de l'image : ce que le
            // ROBOT a compris (après son mapping), pas la touche brute — c'est
            // ce qui permet de vérifier un remappage d'un coup d'œil.
            var actionVisible by remember { mutableStateOf(false) }
            LaunchedEffect(derniereAction.second) {
                if (derniereAction.first.isNotEmpty()) {
                    actionVisible = true
                    delay(2500)
                    actionVisible = false
                }
            }
            if (actionVisible) {
                Text(
                    derniereAction.first.uppercase(),
                    color = ColPrimary, fontSize = 13.sp, letterSpacing = 1.sp,
                    maxLines = 1, softWrap = false,
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .padding(bottom = 16.dp)
                        .background(ColPrimary.copy(alpha = 0.18f), RoundedCornerShape(8.dp))
                        .border(1.dp, ColPrimary.copy(alpha = 0.55f), RoundedCornerShape(8.dp))
                        .padding(horizontal = 14.dp, vertical = 6.dp),
                )
            }

            // Bannière santé — au centre de l'image, là où le regard est.
            if (health != "ok") {
                Column(
                    Modifier
                        .background(ColFrame.copy(alpha = 0.92f), RoundedCornerShape(8.dp))
                        .border(1.dp, ColRed, RoundedCornerShape(8.dp))
                        .padding(16.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Text(
                        if (health == "halte") "FLUX INTERROMPU"
                        else "FLUX INTERROMPU — reconnexion…",
                        color = ColRed, letterSpacing = 1.sp,
                    )
                    if (health == "halte") {
                        // Le lanceur (port 8081) survit à la mort de la GUI : il
                        // est le seul à pouvoir dire si le logiciel du robot
                        // tourne encore. Sans cette distinction, « Reconnecter »
                        // se presse en boucle alors que plus rien n'écoute en
                        // face — décision : pas de relance automatique, mais un
                        // diagnostic lisible et le bouton juste à côté.
                        var logicielEnMarche by remember { mutableStateOf<Boolean?>(null) }
                        var msgRelance by remember { mutableStateOf("") }
                        LaunchedEffect(Unit) {
                            val st = withContext(Dispatchers.IO) {
                                LauncherClient(client.base).status()
                            }
                            logicielEnMarche = if (st.reachable) st.running else null
                        }
                        Text(
                            when (logicielEnMarche) {
                                true -> "Logiciel du robot en marche : c'est le flux qui est tombé."
                                false -> "Logiciel du robot ARRÊTÉ."
                                null -> "Robot injoignable : réseau, ou robot éteint."
                            },
                            color = ColSubtext, fontSize = 11.sp,
                            maxLines = 2,
                        )
                        if (msgRelance.isNotEmpty()) {
                            Text(msgRelance, color = ColPrimary, fontSize = 11.sp, maxLines = 1)
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            SmallBtn("Reconnecter", icon = Icons.Filled.Refresh) { client.retryNow() }
                            // Proposé dès que le lanceur répond : il sait démarrer
                            // la GUI, qu'elle soit morte ou juste en vrac.
                            if (logicielEnMarche != null) {
                                SmallBtn("Redémarrer le logiciel",
                                         icon = Icons.Filled.PlayArrow) {
                                    msgRelance = "Redémarrage demandé…"
                                    onSysteme("start") { msgRelance = it }
                                    // Rouvrir la fenêtre de reconnexion : qui
                                    // demande un redémarrage veut évidemment
                                    // revoir l'image, sans second appui.
                                    client.retryNow()
                                }
                            }
                        }
                    }
                }
            }
        }

        // ── Bande droite : indicateurs et actions ──
        if (afficherHud) BandeHud(bande) {
            Indicateur(Icons.Filled.PowerSettingsNew, "TORQUE", telemetry.torque, ColGreen)
            Indicateur(Icons.Filled.SportsEsports, "MANETTE",
                       inputStatus == "pilote", ColPrimary)
            Trait()
            Spacer(Modifier.weight(1f))
            SmallBtn("Quitter", Modifier.fillMaxWidth(), icon = Icons.Filled.Logout,
                     couleurActif = ColArret, compact = true) { onQuit() }
            Text("OPTIONS", color = ColSubtext, fontSize = 7.sp,
                 letterSpacing = 1.sp, modifier = Modifier.padding(top = 5.dp),
                 maxLines = 1, softWrap = false)
        }
    }
    }

    if (padUi.menuOuvert) {
        MenuOptions(
            client = client,
            padUi = padUi,
            telemetry = telemetry,
            detectionsVisibles = afficherDetections,
            hudVisible = afficherHud,
            videoMjpeg = videoMjpeg,
            onCommande = { client.envoyerCommande(it) },
            onDetections = { afficherDetections = it },
            onHud = { afficherHud = it },
            onVideoMjpeg = onVideoMjpeg,
            onSysteme = onSysteme,
            onFermer = { padUi.menuOuvert = false },
            onQuitterPilotage = onQuit,
        )
    }
  }
}

/**
 * Menu de réglages, à la manière d'un jeu : onglets changés par L1/R1,
 * déplacement au D-pad ou au stick, Croix valide, Rond ou Options ferme.
 * On n'y vient QUE pour changer un paramètre — les informations vivantes
 * restent sur le HUD, qui n'est pas masqué par ce menu.
 */
@Composable
private fun MenuOptions(
    client: HexapodClient,
    padUi: PadUi,
    telemetry: Telemetry,
    detectionsVisibles: Boolean,
    hudVisible: Boolean,
    videoMjpeg: Boolean,
    onCommande: (String) -> Unit,
    onDetections: (Boolean) -> Unit,
    onHud: (Boolean) -> Unit,
    onVideoMjpeg: (Boolean) -> Unit,
    onSysteme: (String, (String) -> Unit) -> Unit,
    onFermer: () -> Unit,
    onQuitterPilotage: () -> Unit,
) {
    val onglets = listOf("ROBOT", "AFFICHAGE", "MANETTE", "SYSTÈME")
    var messageSysteme by remember { mutableStateOf("") }
    val scopeMenu = rememberCoroutineScope()
    val premier = remember { FocusRequester() }
    // Le focus revient au premier élément à chaque changement d'onglet :
    // sans ça il resterait sur un bouton devenu invisible.
    LaunchedEffect(padUi.onglet) {
        repeat(15) {
            if (runCatching { premier.requestFocus() }.isSuccess) return@LaunchedEffect
            delay(60)
        }
    }

    Box(
        Modifier
            .fillMaxSize()
            .background(Color.Black.copy(alpha = 0.82f))
            .windowInsetsPadding(WindowInsets.systemBars.union(WindowInsets.displayCutout)),
        contentAlignment = Alignment.Center,
    ) {
        Column(
            Modifier
                .width(660.dp)
                .background(ColFrame, RoundedCornerShape(16.dp))
                .border(1.dp, ColPrimary, RoundedCornerShape(16.dp))
                .padding(18.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // ── Onglets (L1 / R1) ──
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("L1", color = ColSubtext, fontSize = 11.sp)
                onglets.forEachIndexed { i, titre ->
                    val actif = i == padUi.onglet
                    Text(
                        titre,
                        color = if (actif) ColPrimary else ColSubtext,
                        fontSize = 13.sp, letterSpacing = 1.sp,
                        maxLines = 1, softWrap = false,
                        modifier = Modifier
                            .clickable { padUi.onglet = i }
                            .background(
                                if (actif) ColPrimary.copy(alpha = 0.15f) else Color.Transparent,
                                RoundedCornerShape(6.dp))
                            .padding(horizontal = 10.dp, vertical = 5.dp),
                    )
                }
                Text("R1", color = ColSubtext, fontSize = 11.sp)
            }

            Box(Modifier.fillMaxWidth().height(1.dp).background(ColSubtext.copy(alpha = 0.4f)))

            // ── Contenu de l'onglet ──
            Column(
                Modifier.fillMaxWidth().height(230.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                when (padUi.onglet) {
                    0 -> {
                        LigneMenu("Mode") {
                            ChoixMenu(MODES, telemetry.mode, premier) { onCommande(it) }
                        }
                        LigneMenu("Gait") {
                            ChoixMenu(GAITS.keys.toList(), telemetry.gait, null,
                                      libelle = { GAITS[it] ?: it }) { onCommande(it) }
                        }
                    }
                    1 -> {
                        Bascule("Incruster les détections", detectionsVisibles, premier) {
                            onDetections(!detectionsVisibles)
                        }
                        Bascule("Afficher le HUD", hudVisible, null) { onHud(!hudVisible) }
                        // Repli si le H.264 pose problème sur le terrain
                        // (PLAN_H264 étape 6). Persisté, appliqué à chaud.
                        Bascule("Flux vidéo MJPEG (repli)", videoMjpeg, null) {
                            onVideoMjpeg(!videoMjpeg)
                        }
                    }
                    2 -> OngletManette(client, padUi, premier)
                    else -> {
                        // Réponse du lanceur (relance caméra, bascule réseau…) :
                        // sans ça, appuyer sur un bouton système ne montrait rien.
                        if (messageSysteme.isNotEmpty()) {
                            Text(messageSysteme, color = ColPrimary, fontSize = 11.sp,
                                 maxLines = 1, softWrap = false)
                        }
                        LigneMenu("Caméra") {
                            SmallBtn("Relancer la caméra", icon = Icons.Filled.Refresh) {
                                messageSysteme = "Relance demandée…"
                                scopeMenu.launch(Dispatchers.IO) {
                                    val m = client.relancerCamera()
                                    withContext(Dispatchers.Main) { messageSysteme = m }
                                }
                            }
                        }
                        LigneMenu("Réseau du robot") {
                            SmallBtn("Maison", Modifier.focusRequester(premier),
                                     icon = Icons.Filled.Home,
                                     couleurActif = ColMaison,
                                     couleurTexte = ColMaisonTexte) { onSysteme("maison") { messageSysteme = it } }
                            SmallBtn("Terrain", icon = Icons.Filled.Place,
                                     couleurActif = ColTerrain,
                                     couleurTexte = ColTerrainTexte) { onSysteme("terrain") { messageSysteme = it } }
                        }
                        LigneMenu("Session") {
                            SmallBtn("Écran de connexion", icon = Icons.Filled.Logout) {
                                onQuitterPilotage()
                            }
                            SmallBtn("Arrêter le système", icon = Icons.Filled.PowerSettingsNew,
                                     couleurActif = ColArret) { onSysteme("stop") { messageSysteme = it } }
                        }
                    }
                }
            }

            Text(
                "L1 / R1 : onglets   ·   stick ou croix : déplacer   ·   " +
                "✕ : valider   ·   ○ ou Options : fermer",
                color = ColSubtext, fontSize = 10.sp,
                maxLines = 1, softWrap = false,
            )
        }
    }
}

/**
 * Onglet MANETTE : remappage des touches.
 *
 * La liste vient du ROBOT et y retourne : c'est le même gamepad_mapping.json
 * que la manette branchée sur la Jetson, donc un changement fait ici vaut pour
 * les deux pilotages (décision : une seule configuration).
 *
 * Choisir une action arme la capture — le prochain appui manette devient sa
 * touche, sans agir sur le robot (cf. PadUi.captureAction). Options annule et
 * reste la seule touche non assignable : elle seule ouvre ce menu.
 */
@Composable
private fun ColumnScope.OngletManette(client: HexapodClient, padUi: PadUi,
                                      premier: FocusRequester) {
    var touches by remember { mutableStateOf<List<Touche>?>(null) }
    var message by remember { mutableStateOf("Chargement…") }

    LaunchedEffect(Unit) {
        val lues = withContext(Dispatchers.IO) { client.chargerMapping() }
        touches = lues
        message = if (lues == null) "Configuration du robot illisible."
                  else "Choisis une action, puis appuie sur la touche voulue."
    }

    // Une touche vient d'être capturée : le robot l'assigne et renvoie soit la
    // liste à jour, soit la raison du refus (à afficher telle quelle).
    LaunchedEffect(padUi.captureResultat) {
        val capture = padUi.captureResultat ?: return@LaunchedEffect
        padUi.captureResultat = null
        message = "Envoi au robot…"
        val res = withContext(Dispatchers.IO) {
            client.assignerTouche(capture.first, capture.second)
        }
        if (res.raison.isEmpty()) {
            touches = res.touches ?: touches
            message = "Touche assignée — elle vaut aussi pour la manette du robot."
        } else {
            message = res.raison
        }
    }

    val enCapture = padUi.captureAction
    val liste = touches

    Text(
        if (enCapture != null) "Appuie sur la touche à assigner   ·   Options annule"
        else message,
        color = if (enCapture != null) ColPrimary else ColSubtext,
        fontSize = 12.sp, maxLines = 1, softWrap = false,
    )

    if (liste != null) {
        val premiereLibre = liste.indexOfFirst { !it.verrouille }
        Column(
            Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            liste.forEachIndexed { i, t ->
                LigneTouche(t, if (i == premiereLibre) premier else null,
                            actif = t.action == enCapture) {
                    padUi.captureAction = t.action
                }
            }
        }
    }
}

/** Une action et sa touche. Les actions verrouillées s'affichent (pour qu'on
 *  sache où est Options) mais ne sont pas cliquables. */
@Composable
private fun LigneTouche(t: Touche, ancre: FocusRequester?, actif: Boolean,
                        onRemap: () -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(t.libelleAction, color = ColText, fontSize = 12.sp,
             maxLines = 1, softWrap = false, modifier = Modifier.weight(1f))
        if (t.verrouille) {
            Icon(Icons.Filled.Lock, null, tint = ColSubtext,
                 modifier = Modifier.size(12.dp))
            Text(t.libelle, color = ColSubtext, fontSize = 11.sp,
                 maxLines = 1, softWrap = false,
                 modifier = Modifier.padding(start = 5.dp, end = 8.dp))
        } else {
            SmallBtn(t.libelle,
                     if (ancre != null) Modifier.focusRequester(ancre) else Modifier,
                     actif = actif, compact = true) { onRemap() }
        }
    }
}

/** Une ligne du menu : intitulé à gauche, choix à droite. */
@Composable
private fun LigneMenu(titre: String, contenu: @Composable RowScope.() -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(titre, color = ColSubtext, fontSize = 11.sp, letterSpacing = 1.sp,
             maxLines = 1, softWrap = false, modifier = Modifier.width(120.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), content = contenu)
    }
}

/** Série de choix exclusifs (mode, gait) — l'actif est rempli. */
@Composable
private fun RowScope.ChoixMenu(
    valeurs: List<String>, actuel: String, ancre: FocusRequester?,
    libelle: (String) -> String = { it },
    onChoix: (String) -> Unit,
) {
    valeurs.forEachIndexed { i, v ->
        SmallBtn(
            libelle(v),
            if (i == 0 && ancre != null) Modifier.focusRequester(ancre) else Modifier,
            actif = v == actuel,
        ) { onChoix(v) }
    }
}

/** Réglage à deux états. */
@Composable
private fun Bascule(titre: String, actif: Boolean, ancre: FocusRequester?,
                    onBascule: () -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(titre, color = ColText, fontSize = 13.sp, modifier = Modifier.weight(1f))
        SmallBtn(
            if (actif) "Activé" else "Désactivé",
            if (ancre != null) Modifier.focusRequester(ancre) else Modifier,
            icon = if (actif) Icons.Filled.Check else Icons.Filled.Close,
            actif = actif,
        ) { onBascule() }
    }
}

private val MODES = listOf("standard", "race", "offroad", "quad", "block")
private val GAITS = linkedMapOf(
    "walk1" to "tripod", "walk2" to "ripple", "walk3" to "wave",
    "walk15" to "amble", "walk25" to "ripple+", "walkwave" to "seq",
)


/** Bande latérale du HUD, dans la marge laissée par la vidéo 16:9. */
@Composable
private fun BandeHud(largeur: Dp, contenu: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier
            .width(largeur)
            .fillMaxHeight()
            .padding(horizontal = 4.dp, vertical = 8.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        content = contenu,
    )
}

/** Mesure du HUD : icône, valeur, unité. */
@Composable
private fun Mesure(icon: ImageVector, valeur: String, unite: String, couleur: Color) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
    ) {
        Icon(icon, contentDescription = null, tint = couleur, modifier = Modifier.size(12.dp))
        Spacer(Modifier.width(3.dp))
        Text(valeur, color = couleur, fontFamily = FontFamily.Monospace,
             fontSize = 12.sp, maxLines = 1, softWrap = false)
        Text(unite, color = couleur.copy(alpha = 0.7f),
             fontFamily = FontFamily.Monospace, fontSize = 8.sp)
    }
}

/** Étiquette du HUD : intitulé discret au-dessus de sa valeur. */
@Composable
private fun Etiquette(titre: String, valeur: String) {
    Column(
        Modifier.fillMaxWidth().padding(vertical = 5.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(titre, color = ColSubtext, fontSize = 8.sp, letterSpacing = 1.sp,
             maxLines = 1, softWrap = false)
        Text(valeur.uppercase(), color = ColPrimary, fontSize = 11.sp,
             maxLines = 1, softWrap = false)
    }
}

/** Indicateur allumé / éteint du HUD (torque, manette). */
@Composable
private fun Indicateur(icon: ImageVector, titre: String, actif: Boolean, couleur: Color) {
    val c = if (actif) couleur else ColSubtext
    Column(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Icon(icon, contentDescription = null, tint = c, modifier = Modifier.size(18.dp))
        Text(titre, color = c, fontSize = 8.sp, letterSpacing = 0.5.sp,
             maxLines = 1, softWrap = false)
    }
}

/** Voyant de liaison (vert = télémétrie fraîche). */
@Composable
private fun Voyant(ok: Boolean) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(7.dp).background(if (ok) ColGreen else ColRed, CircleShape))
        Spacer(Modifier.width(4.dp))
        Text(if (ok) "LIÉ" else "PERDU", color = if (ok) ColGreen else ColRed,
             fontSize = 9.sp, letterSpacing = 1.sp, maxLines = 1, softWrap = false)
    }
}

/** Séparateur horizontal discret entre deux blocs du HUD. */
@Composable
private fun Trait() {
    Box(
        Modifier
            .fillMaxWidth()
            .padding(vertical = 8.dp)
            .height(1.dp)
            .background(ColSubtext.copy(alpha = 0.35f)),
    )
}


