# Suivi Rocket League

Petit outil perso qui enregistre chaque match de Rocket League et affiche le ratio victoires/défaites par mode, pour la session, la journée ou la semaine, dans une fenêtre faite pour un second écran.

Il lit la [Stats API officielle](https://www.rocketleague.com/en/developer/stats-api) du jeu, qui diffuse les événements du match en local sur le PC. Rien n'est injecté dans le jeu et aucune donnée n'est envoyée sur Internet.

![La fenêtre du suivi : ratio de la session, match en cours, rang et courbe du MMR, liste des matchs](captures/interface.png)

Le tableau des scores d'un match, en cliquant dessus :

![Tableau des scores : score, buts, passes, arrêts, tirs et démolitions de chaque joueur](captures/tableau-des-scores.png)

*Captures faites avec des données fictives.*

**Prévu pour :** Windows, Rocket League sur Steam.

## Installation

### 1. Python

Python 3.9 ou plus est la seule dépendance : il n'y a aucun paquet `pip` à installer.

Dans un terminal, vérifie s'il est déjà là :

```
py --version
```

Sinon, installe-le :

```
winget install Python.Python.3.13
```

Tu peux aussi le télécharger sur [python.org](https://www.python.org/downloads/), en cochant « Add python.exe to PATH ». Ouvre ensuite un nouveau terminal.

### 2. Les fichiers

Mets ces fichiers dans un même dossier, où tu as le droit d'écrire (pas dans `Program Files`) :

| Fichier | Rôle |
|---|---|
| `rl_tracker.py` | L'outil |
| `interface.html` | La page affichée dans la fenêtre du suivi |
| `rangs.json` | Les seuils de MMR de chaque rang et division, à mettre à jour chaque saison |
| `Suivi_RL.pyw` | Lance le suivi par double-clic, sans aucune fenêtre noire |
| `Lancer_suivi.bat` | Pareil (une fenêtre noire apparaît une fraction de seconde), et lance les commandes en mode terminal |
| `Steam_avec_suivi.bat` | Lance le suivi en même temps que le jeu, depuis Steam |

### 3. Activer la Stats API

1. Ferme Rocket League.
2. Double-clique sur `Suivi_RL.pyw`.
3. Clique sur **Activer** dans le bandeau « La Stats API n'est pas activée ».

L'outil modifie `TAStatsAPI.ini` (ou `DefaultStatsAPI.ini`) dans `rocketleague\TAGame\Config`, après en avoir fait une copie `.bak`. S'il ne trouve pas le jeu, ajoute ceci toi-même dans ce fichier :

```ini
[TAGame.MatchStatsExporter_TA]
Port=49123
PacketSendRate=5
```

### 4. Lancement automatique (facultatif)

**Avec Steam :** clic droit sur Rocket League → Propriétés → Général → Options de lancement, puis colle cette ligne avec ton chemin :

```
"C:\chemin\vers\Steam_avec_suivi.bat" %command%
```

Une fenêtre noire vide s'ouvre en plus de celle du suivi : elle sert à lancer le jeu, laisse-la ouverte. Pour revenir en arrière, vide le champ.

**Avec Windows :** `Win + R`, tape `shell:startup`, et place dans ce dossier un raccourci vers `Suivi_RL.pyw`. Le suivi attendra que le jeu démarre ; tant que sa fenêtre est ouverte, il tourne.

## Utilisation

Laisse la fenêtre du suivi ouverte pendant que tu joues. Seuls les matchs joués pendant qu'elle est ouverte sont enregistrés.

### L'interface

Double-clique sur `Suivi_RL.pyw` (ou `Lancer_suivi.bat`) : une fenêtre s'ouvre (Chrome sans onglets, sinon Edge, sinon ton navigateur par défaut). Elle se met à jour toute seule :

- **Session :** le ratio en grand, après chaque match, et le score du match en cours.
- **Par mode :** victoires, défaites, ratio et MMR, pour la session, aujourd'hui, 7 jours ou tout.
- **MMR estimé :** la courbe par mode classé. Les losanges sont les valeurs que tu as saisies, le pointillé l'estimation après chaque match. Le champ en dessous sert à noter le MMR affiché par le jeu.
- **Matchs :** la liste, avec les boutons `V`, `D` et `Ignorer` pour corriger un résultat. Clique sur un match pour voir son tableau des scores : score, buts, passes, arrêts, tirs et démolitions de chaque joueur. Les matchs enregistrés avant l'ajout de ce tableau n'ont que les buts, passes et arrêts.
- **Bandeaux en haut :** activer la Stats API, nommer un mode inconnu, choisir ton pseudo si tu n'es pas reconnu.

À la fermeture du jeu, le bilan de la session reste affiché. Une nouvelle session commence à la connexion suivante.

**Fermer la fenêtre arrête le suivi**, quelques secondes plus tard. Rien n'est perdu : les matchs déjà joués restent dans les bilans du jour et de la semaine. Seule la session repart de zéro au prochain lancement. Un match en cours au moment de la fermeture n'est pas enregistré.

La page n'est accessible que depuis ton PC (par défaut `http://127.0.0.1:8770/`). Les messages du suivi vont dans `suivi.log`, à côté de `matchs.json`.

### Le terminal

`Lancer_suivi.bat --console` (ou `python rl_tracker.py --console`) lance le suivi sans interface : tout se passe dans le terminal, comme avant.

- **Au lancement :** bilan du jour et des 7 derniers jours.
- **Pendant la session :** une ligne par match, et le ratio de la session tout en bas, mis à jour sur place.
- **À la fermeture du jeu, ou avec `Ctrl + C` :** bilan de la session, puis de la journée si tu avais déjà joué avant.

```
19:18  2v2 classé         VICTOIRE  3-1
19:31  2v2 classé         DÉFAITE  1-2
19:40  3v3 classé         VICTOIRE  2-0
Session : 2V 1D 67 % | 3v3 classé 1V 0D 100 % | 2v2 classé 1V 1D 50 %
```

### Commandes

À taper dans un terminal ouvert dans le dossier de l'outil. Si `python` n'est pas reconnu, remplace-le par `py`.

| Commande | Effet |
|---|---|
| `python rl_tracker.py` | Lance le suivi et ouvre l'interface (les messages restent dans ce terminal) |
| `python rl_tracker.py --console` | Lance le suivi sans interface |
| `python rl_tracker.py bilan` | Bilan du jour |
| `python rl_tracker.py bilan hier` | Aussi : `semaine`, `tout`, ou une date comme `2026-12-29` |
| `python rl_tracker.py mmr 2v2 1114` | Note le MMR affiché par le jeu |
| `python rl_tracker.py mmr` | MMR actuel et gain moyen de chaque mode |
| `python rl_tracker.py corriger V` | Corrige le dernier match : `V`, `D` ou `ignorer` |
| `python rl_tracker.py nommer 61 "4v4 classé" --classe` | Nomme un « Mode inconnu #61 » (sans `--classe` pour un mode casual) |
| `python rl_tracker.py moi "MonPseudo"` | Indique ton pseudo si tu n'es pas reconnu |

Elles marchent aussi quand le suivi tourne, et l'interface fait la même chose avec ses boutons.

### MMR

La Stats API ne donne pas le MMR. L'outil l'estime à partir de la dernière valeur saisie (dans l'interface ou avec `mmr`), idéalement entre deux matchs :

- `1114` : valeur exacte, aucun match joué dans ce mode depuis la saisie.
- `~1133` : estimation.

**MMR d'un match précis :** dans la liste des matchs, clique sur le MMR d'un match classé (`~1133` ou `MMR ?`) et tape celui affiché par le jeu à la fin de ce match, puis `Entrée`. Vide + `Entrée` retire la saisie. Pratique en placement, où le MMR bouge beaucoup : une saisie faite juste après un match devient le MMR de fin de ce match, sans ajouter un second point à la courbe.

**Colonne `+/−` :** le gain ou la perte réels sur la période, d'après les MMR saisis. Précédé de `~` quand une partie est estimée, par exemple pour les premiers matchs d'un mode, avant toute saisie.

Il compte 9,5 points par match au départ, puis mesure ta vraie moyenne quand tu as saisi plusieurs valeurs. Pour voir ton MMR en jeu, active son affichage dans les paramètres de Rocket League.

## Rangs et divisions

L'insigne, la division et le MMR manquant viennent de ton MMR (saisi ou estimé) et des seuils de `rangs.json`. Psyonix ne publie pas ces seuils : ceux fournis sont une estimation de la communauté pour la saison 25 ([OmniStats](https://omnistats.org/mmr-chart)).

**À chaque saison :** ouvre `rangs.json` avec un éditeur de texte, change `saison` et les nombres, puis enregistre. La fenêtre se met à jour sans relancer le suivi. Chaque ligne donne le MMR d'entrée des divisions I à IV :

```json
"Champion II": [1195, 1214, 1248, 1282],
```

En cas d'erreur dans le fichier, un bandeau indique la ligne à corriger. Pour ajouter un mode, copie un bloc entier et change son numéro (celui de la commande `nommer`).

**Images des rangs :** elles sont dans le dossier `rangs`, nommées `1.png` (Bronze I) à `22.png` (Supersonic Legend), en PNG ou WebP. Un rang sans image garde l'insigne dessiné par l'outil. Elles viennent du [wiki Rocket League](https://rocketleague.fandom.com/) et appartiennent à Epic Games / Psyonix.

Le jeu laisse une petite marge avant de rétrograder : ton rang en jeu peut différer d'une division près d'un seuil.

## Règles de calcul

- **Match quitté avant la fin :** défaite en classé, ignoré en casual.
- **Journée :** elle va de 5 h à 5 h, pour ne pas couper une session tardive.
- **Tournois et matchs privés :** comptés dans les ratios, sans estimation de MMR.

L'heure de bascule et le gain par défaut se changent en haut de `rl_tracker.py` (`HEURE_BASCULE`, `MMR_PAR_MATCH`).

## Données

| Fichier | Contenu |
|---|---|
| `matchs.json` | Tout l'historique. C'est le seul fichier à sauvegarder ou à copier pour changer de PC. |
| `matchs.json.bak` | Version précédente, avant le dernier enregistrement |
| `matchs.lock` | Empêche deux suivis de tourner en même temps, à laisser en place. Contient le numéro du processus et le port de l'interface. |
| `matchs.tmp` | Fichier temporaire pendant un enregistrement |
| `suivi.log` | Messages du suivi lancé sans terminal (`suivi.log.1` : les plus anciens) |

Ces fichiers contiennent les pseudos et identifiants des joueurs croisés : ils sont exclus de git (`.gitignore`).

Pour mettre l'outil à jour, remplace `rl_tracker.py`, `interface.html`, `rangs.json` et le dossier `rangs`, et garde `matchs.json`.

## En cas de problème

**Il reste sur « En attente de Rocket League... »**
Relance le jeu après avoir activé la Stats API. Une mise à jour du jeu peut la désactiver : relance le suivi, il le détecte et propose de la réactiver.

**« JOUEUR NON RECONNU »**
Utilise la commande `moi` avec ton pseudo en jeu. Les matchs déjà enregistrés sont complétés.

**« Le suivi tourne déjà »**
Avec l'interface, relancer l'outil rouvre simplement la fenêtre du suivi en cours. Si l'ancien suivi tourne dans un terminal ou ne répond plus, une boîte propose de le remplacer (en mode `--console` : appuie sur `F` dans les 10 secondes). Sinon, ferme `python.exe` ou `pythonw.exe` dans le Gestionnaire des tâches.

**Rien ne s'ouvre au double-clic**
Regarde la fin de `suivi.log`. Si le fichier n'existe pas, lance `Lancer_suivi.bat --console` pour voir l'erreur.

**La fenêtre affiche « Suivi arrêté »**
Le suivi s'est arrêté (voir `suivi.log`). Ferme la fenêtre et relance `Suivi_RL.pyw`.

**Le port 8770 est pris par un autre programme**
L'outil essaie 8771, 8772... tout seul. Pour en choisir un autre, définis la variable d'environnement `RL_WEB_PORT`.

**« matchs.json est illisible »**
Remplace-le par `matchs.json.bak`, en le renommant. L'outil n'écrit plus dans le fichier tant qu'il est illisible : avec l'interface, le suivi continue et garde les nouveaux matchs en mémoire, puis les enregistre dès que le fichier est réparé.

**Le jeu ne démarre plus depuis Steam**
Vide les options de lancement et utilise le démarrage avec Windows.

## Limites connues

- Les numéros de mode ne sont pas documentés par Psyonix : un nom peut manquer ou être faux. La commande `nommer` le corrige.
- Le comportement en cas d'abandon (forfait) n'est pas documenté. Si un résultat est faux, utilise `corriger`.

## Tests

```
python -m unittest discover -s tests -v
```

Un faux serveur TCP rejoue des matchs (victoire, défaite, match quitté, quitté puis rejoint, coupure entre deux matchs, mode inconnu...). Les tests travaillent dans un dossier temporaire grâce aux variables `RL_DB` (fichier de données) et `RL_PORT` (port de la Stats API) : `matchs.json` n'est jamais touché.

## Mentions légales

Projet de fan, gratuit et non officiel.

> Portions of the materials used are trademarks and/or copyrighted works of Epic Games, Inc. All rights reserved by Epic. This material is not official and is not endorsed by Epic.

## Désinstallation

Vide les options de lancement Steam, supprime le raccourci de démarrage s'il existe, puis supprime le dossier. Pour désactiver la Stats API, mets `PacketSendRate=0` dans le fichier `.ini`.
