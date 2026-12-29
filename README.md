# Suivi Rocket League

Petit outil perso qui enregistre chaque match de Rocket League et affiche le ratio victoires/défaites par mode, pour la session, la journée ou la semaine.

Il lit la [Stats API officielle](https://www.rocketleague.com/en/developer/stats-api) du jeu, qui diffuse les événements du match en local sur le PC. Rien n'est injecté dans le jeu et aucune donnée n'est envoyée sur Internet.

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
| `Lancer_suivi.bat` | Lance le suivi par double-clic |
| `Steam_avec_suivi.bat` | Lance le suivi en même temps que le jeu, depuis Steam |

### 3. Activer la Stats API

1. Ferme Rocket League.
2. Double-clique sur `Lancer_suivi.bat`.
3. Réponds `o` quand il propose d'activer la Stats API.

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

Une fenêtre vide s'ouvre en plus de celle du suivi : elle sert à lancer le jeu, laisse-la ouverte. Pour revenir en arrière, vide le champ.

**Avec Windows :** `Win + R`, tape `shell:startup`, et place dans ce dossier un raccourci vers `Lancer_suivi.bat`. Le suivi attendra que le jeu démarre.

## Utilisation

Laisse la fenêtre du suivi ouverte pendant que tu joues. Seuls les matchs joués pendant qu'il tourne sont enregistrés.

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
| `python rl_tracker.py` | Lance le suivi |
| `python rl_tracker.py bilan` | Bilan du jour |
| `python rl_tracker.py bilan hier` | Aussi : `semaine`, `tout`, ou une date comme `2026-12-29` |
| `python rl_tracker.py mmr 2v2 1114` | Note le MMR affiché par le jeu |
| `python rl_tracker.py mmr` | MMR actuel et gain moyen de chaque mode |
| `python rl_tracker.py corriger V` | Corrige le dernier match : `V`, `D` ou `ignorer` |
| `python rl_tracker.py nommer 61 "4v4 classé" --classe` | Nomme un « Mode inconnu #61 » (sans `--classe` pour un mode casual) |
| `python rl_tracker.py moi "MonPseudo"` | Indique ton pseudo si tu n'es pas reconnu |

Elles marchent aussi quand le suivi tourne. Seule exception : après `moi`, relance le suivi.

### MMR

La Stats API ne donne pas le MMR. L'outil l'estime à partir de la dernière valeur saisie avec `mmr`, idéalement entre deux matchs :

- `1114` : valeur exacte, aucun match joué dans ce mode depuis la saisie.
- `~1133` : estimation.

Il compte 9,5 points par match au départ, puis mesure ta vraie moyenne quand tu as saisi plusieurs valeurs. Pour voir ton MMR en jeu, active son affichage dans les paramètres de Rocket League.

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
| `matchs.lock` | Empêche deux suivis de tourner en même temps, à laisser en place |

Pour mettre l'outil à jour, remplace `rl_tracker.py` et garde `matchs.json`.

## En cas de problème

**Il reste sur « En attente de Rocket League... »**
Relance le jeu après avoir activé la Stats API. Une mise à jour du jeu peut la désactiver : relance le suivi, il le détecte et propose de la réactiver.

**« JOUEUR NON RECONNU »**
Utilise la commande `moi` avec ton pseudo en jeu. Les matchs déjà enregistrés sont complétés.

**« Le suivi tourne déjà »**
Appuie sur `F` dans les 10 secondes pour remplacer l'ancien suivi. Sinon, ferme `python.exe` dans le Gestionnaire des tâches.

**« matchs.json est illisible »**
Remplace-le par `matchs.json.bak`, en le renommant.

**Le jeu ne démarre plus depuis Steam**
Vide les options de lancement et utilise le démarrage avec Windows.

## Limites connues

- Les numéros de mode ne sont pas documentés par Psyonix : un nom peut manquer ou être faux. La commande `nommer` le corrige.
- Le comportement en cas d'abandon (forfait) n'est pas documenté. Si un résultat est faux, utilise `corriger`.

## Désinstallation

Vide les options de lancement Steam, supprime le raccourci de démarrage s'il existe, puis supprime le dossier. Pour désactiver la Stats API, mets `PacketSendRate=0` dans le fichier `.ini`.
