#!/usr/bin/env python3
"""Suivi victoires/defaites Rocket League, base sur la Stats API officielle.

  python rl_tracker.py                    lance le suivi et ouvre l'interface
  python rl_tracker.py --console          lance le suivi dans le terminal seulement
  python rl_tracker.py bilan [jour|hier|semaine|tout|AAAA-MM-JJ]
  python rl_tracker.py mmr 2v2 1114       note le MMR affiche par le jeu (sans argument : liste)
  python rl_tracker.py corriger V|D|ignorer   corrige le dernier match
  python rl_tracker.py nommer 61 "4v4 classe" --classe
  python rl_tracker.py moi "MonPseudo"    si le joueur n'est pas reconnu

Donnees : matchs.json, a cote de ce script. Python 3.9+, aucune dependance.
"""
import codecs
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

try:
    import msvcrt
    import winreg
except ImportError:
    msvcrt = winreg = None

ICI = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("RL_DB") or ICI / "matchs.json")
HOST, PORT = "127.0.0.1", int(os.environ.get("RL_PORT", 49123))
# hors de la plage dynamique de Windows (49152+), ou un autre programme peut deja ecouter
WEB_PORT = int(os.environ.get("RL_WEB_PORT", 8770))
PAGE = ICI / "interface.html"
RANGS_PATH = Path(os.environ.get("RL_RANGS") or ICI / "rangs.json")  # seuils de MMR, a changer chaque saison
MMR_PAR_MATCH = 9.5   # par defaut, tant que les MMR saisis ne permettent pas de le mesurer
HEURE_BASCULE = 5     # un match joue a 1h du matin compte pour la veille
STEAM64_BASE = 76561197960265728
MATCHS_ENVOYES = 300  # matchs les plus recents montres dans l'interface

# id -> (nom, classe). IDs connus de la communaute, non documentes par Psyonix.
MODES = {
    1: ("1v1 casual", False), 2: ("2v2 casual", False), 3: ("3v3 casual", False),
    4: ("4v4 casual", False), 6: ("Match privé", False),
    10: ("1v1 classé", True), 11: ("2v2 classé", True), 13: ("3v3 classé", True),
    27: ("Hoops classé", True), 28: ("Rumble classé", True),
    29: ("Dropshot classé", True), 30: ("Snow Day classé", True),
    34: ("Tournoi", False),
}


def maintenant():
    return datetime.now().isoformat(timespec="seconds")


# ---------- stockage ----------
class Illisible(Exception):
    """matchs.json ne se lit pas : on n'y touche plus tant qu'il n'est pas repare."""


class Store:
    """Historique partage entre le suivi, l'interface web et les commandes du terminal.

    Chaque modification relit d'abord le fichier (une autre fenetre a pu le changer),
    puis l'ecrit. Le verrou protege les acces depuis les fils de l'interface.
    """
    def __init__(self, path=DB_PATH):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.data = self._vide()
        self.erreur = None        # message si le fichier est illisible
        self.en_attente = []      # matchs termines pendant que le fichier etait illisible
        self.generation = 0       # change a chaque lecture ou ecriture
        self._vu = None
        try:
            self.load()
        except Illisible:
            pass  # self.erreur est rempli : a l'appelant de decider

    @staticmethod
    def _vide():
        return {"joueur": None, "modes": {}, "mmr": [], "matchs": []}

    def _signature(self):
        try:
            st = self.path.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def load(self):
        """Relit le fichier. S'il est illisible, garde les donnees en memoire et leve Illisible."""
        with self.lock:
            sig = self._signature()
            if not self.path.exists():
                self._vu, self.erreur = sig, None  # fichier supprime : on repart des donnees en memoire
                return
            for essai in range(10):
                try:
                    txt = self.path.read_text(encoding="utf-8-sig")
                    break
                except PermissionError:  # Windows : remplacement en cours par une autre fenetre
                    if essai == 9:
                        raise
                    time.sleep(0.2)
            try:
                lu = json.loads(txt)
                if not isinstance(lu, dict):
                    raise ValueError("le contenu n'est pas un objet JSON")
            except ValueError as e:
                self._vu = sig
                self.erreur = (f"{self.path.name} est illisible ({e}).\n"
                               f"Corrige-le, ou remplace-le par {self.path.name}.bak. Rien n'a été modifié.")
                raise Illisible(self.erreur) from None
            data = self._vide()
            data.update(lu)
            self.data, self.erreur, self._vu = data, None, sig
            self.generation += 1

    def recharger_si_modifie(self):
        """Relit le fichier s'il a change depuis la derniere lecture. False s'il est illisible."""
        with self.lock:
            if self._signature() != self._vu:
                try:
                    self.load()
                except Illisible:
                    return False
                if self.en_attente:
                    self._vider_attente()
                    self.save()
            return self.erreur is None

    def save(self):
        """Ecriture atomique : un plantage ne peut pas laisser un fichier a moitie ecrit."""
        with self.lock:
            if self.erreur:
                raise Illisible(self.erreur)  # ne jamais ecraser un fichier qu'on n'a pas pu lire
            tmp = self.path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            if self.path.exists():
                shutil.copy2(self.path, str(self.path) + ".bak")
            for essai in range(10):
                try:
                    os.replace(tmp, self.path)
                    break
                except PermissionError:  # Windows : fichier ouvert ailleurs un instant
                    if essai == 9:
                        raise
                    time.sleep(0.3)
            self._vu = self._signature()
            self.generation += 1

    def _modifier(self, fn):
        """Relit, applique fn(data), enregistre. Leve Illisible sans rien ecrire."""
        with self.lock:
            self.load()
            if self.erreur:
                raise Illisible(self.erreur)
            self._vider_attente()
            res = fn(self.data)
            self.save()
            return res

    def mode(self, pid):
        m = self.data["modes"].get(str(pid))
        if m:
            return m["nom"], m["classe"]
        return MODES.get(pid, (f"Mode inconnu #{pid}", False))

    def modes_inconnus(self):
        """{id: nombre de matchs} des modes ni connus ni nommes."""
        n = {}
        for m in self.data["matchs"]:
            pid = m.get("mode")
            if isinstance(pid, int) and pid not in MODES and str(pid) not in self.data["modes"]:
                n[pid] = n.get(pid, 0) + 1
        return n

    def modes_classes(self):
        ids = set(MODES) | {int(k) for k in self.data["modes"] if k.lstrip("-").isdigit()}
        return sorted(i for i in ids if self.mode(i)[1])

    def net(self, mode, apres, avant="9999"):
        """Victoires moins defaites (match quitte = defaite) entre deux dates."""
        return sum(1 if m["resultat"] == "V" else -1 for m in self.data["matchs"]
                   if m["mode"] == mode and m["resultat"] in ("V", "D", "Q") and apres < m["date"] <= avant)

    def gain(self, mode):
        """(MMR moyen par match, mesure ?) d'apres les MMR saisis."""
        pts, total, poids = self.saisies(mode), 0, 0
        for a, b in zip(pts, pts[1:]):
            n, delta = self.net(mode, a["date"], b["date"]), b["valeur"] - a["valeur"]
            # hors de cette plage : matchs non suivis ou reset de saison, on ignore
            if n and 5 <= delta / n <= 15:
                total, poids = total + abs(delta), poids + abs(n)
        return (total / poids, True) if poids >= 3 else (MMR_PAR_MATCH, False)

    def mmr_actuel(self, mode):
        """(MMR actuel arrondi, exact ?) : exact juste apres une saisie, sinon estime. None sans saisie."""
        pts = self.saisies(mode)
        if not pts:
            return None
        last = pts[-1]
        joue = any(m["mode"] == mode and m["date"] > last["date"] and m["resultat"] in ("V", "D", "Q")
                   for m in self.data["matchs"])
        val = last["valeur"] + self.net(mode, last["date"]) * self.gain(mode)[0]
        return round(val), not joue

    def mmr(self, mode):
        """MMR actuel en texte, precede de ~ s'il est estime."""
        a = self.mmr_actuel(mode)
        return "" if a is None else f"{'' if a[1] else '~'}{a[0]}"

    def saisies(self, mode):
        """MMR saisis pour ce mode, du plus ancien au plus recent."""
        return sorted((e for e in self.data["mmr"] if e["mode"] == mode), key=lambda e: e["date"])

    def courbe(self, mode):
        """Points du MMR : un par match (estime, ou saisi juste apres le match), plus les saisies isolees.

        Une saisie faite apres un match et avant le suivant du meme mode est le MMR de fin de
        ce match : elle remplace son estimation au lieu d'ajouter un second point.
        """
        g = self.gain(mode)[0]
        evts = sorted([(e["date"], 0, e) for e in self.data["mmr"] if e["mode"] == mode]
                      + [(m["date"], 1, m) for m in self.data["matchs"]
                         if m["mode"] == mode and m["resultat"] in ("V", "D", "Q")], key=lambda x: (x[0], x[1]))
        pts, val, attente = [], None, None  # attente : point du dernier match, sans saisie depuis
        for date, saisie, x in evts:
            if saisie == 0:
                val = x["valeur"]
                if attente is not None:
                    attente.update(v=val, saisi=True)
                    attente = None
                else:
                    pts.append({"t": date, "v": val, "saisi": True})
            else:
                if val is not None:
                    val += g if x["resultat"] == "V" else -g
                attente = {"t": date, "v": None if val is None else round(val, 1), "saisi": False,
                           "r": x["resultat"], "g": x["guid"]}
                pts.append(attente)
        return [p for p in pts if p["v"] is not None]  # matchs d'avant la premiere saisie

    def variation(self, mode, debut, pts=None):
        """(gain ou perte de MMR depuis `debut`, exact ?) d'apres la courbe ; None sans match.

        Sans valeur connue avant la periode (premiers matchs d'un mode, placements), le depart
        est estime en retirant le gain moyen des matchs joues avant la premiere valeur connue.
        """
        ms = [m for m in self.data["matchs"]
              if m["mode"] == mode and m["resultat"] in ("V", "D", "Q") and m["date"] >= debut]
        if not ms:
            return None
        pts = self.courbe(mode) if pts is None else pts
        dans = [p for p in pts if p["t"] >= debut]
        g = self.gain(mode)[0]
        if not dans:
            return round(sum(1 if m["resultat"] == "V" else -1 for m in ms) * g), False
        avant = [p for p in pts if p["t"] < debut]
        if avant:
            depart, exact = avant[-1]["v"], avant[-1]["saisi"]
        else:
            p0 = dans[0]
            k = sum(1 if m["resultat"] == "V" else -1 for m in ms if m["date"] <= p0["t"])
            if not p0["saisi"]:  # estimation : p0 compte deja ses matchs depuis une saisie anterieure
                k = 0
            depart, exact = p0["v"] - k * g, k == 0 and p0["saisi"] and "g" not in p0
        return round(dans[-1]["v"] - depart), exact and dans[-1]["saisi"]

    def find_mode(self, txt):
        """'2v2', '2v2 classe', 'hoops' ou un identifiant -> id d'un mode classe."""
        ok = [i for i in self.modes_classes()
              if txt == str(i) or self.mode(i)[0].lower().startswith(txt.lower())]
        return ok[0] if len(ok) == 1 else None

    # --- modifications, communes au terminal et a l'interface ---
    def _fusion(self, match):
        for old in self.data["matchs"][-5:]:  # deja note a l'instant par un autre suivi
            ecart = datetime.fromisoformat(match["date"]) - datetime.fromisoformat(old["date"])
            if old["guid"] == match["guid"] and old["resultat"] != "Q" and ecart < timedelta(seconds=30):
                return
        for old in reversed(self.data["matchs"][-20:]):
            if old["guid"] == match["guid"] and old["resultat"] == "Q":
                old.update(match)
                break
        else:
            self.data["matchs"].append(match)

    def _vider_attente(self):
        for m in self.en_attente:
            self._fusion(m)
        self.en_attente = []

    def add(self, match):
        """Ajoute un match. Un match quitte puis rejoint est complete, pas duplique.

        Si le fichier est illisible, le match est garde en memoire (False) et sera
        enregistre des que le fichier sera repare.
        """
        with self.lock:
            try:
                self._modifier(lambda d: self._fusion(match))
                return True
            except Illisible:
                self.en_attente.append(match)
                return False

    def saisir_mmr(self, mode, valeur):
        """Note le MMR affiche par le jeu. Retourne l'estimation d'avant ('' si aucune)."""
        if self.mode(mode)[0].startswith("Mode inconnu") or not self.mode(mode)[1]:
            raise ValueError("Ce mode n'est pas un mode classé.")
        valeur = int(valeur)
        if not 0 <= valeur <= 5000:
            raise ValueError("Le MMR doit être compris entre 0 et 5000.")

        def f(d):
            avant = self.mmr(mode)
            d["mmr"].append({"date": maintenant(), "mode": mode, "valeur": valeur})
            return avant
        return self._modifier(f)

    def _saisie_du_match(self, ms, m):
        """Saisie faite apres ce match et avant le match suivant du meme mode, ou None."""
        suivant = min((x["date"] for x in ms if x["mode"] == m["mode"] and x["date"] > m["date"]
                       and x["resultat"] in ("V", "D", "Q")), default="9999")
        return next((e for e in self.saisies(m["mode"]) if m["date"] < e["date"] < suivant), None)

    def mmr_apres_match(self, valeur, index, guid=None):
        """Fixe le MMR affiche a la fin d'un match classe (None : retire la saisie)."""
        if valeur is not None:
            valeur = int(valeur)
            if not 0 <= valeur <= 5000:
                raise ValueError("Le MMR doit être compris entre 0 et 5000.")

        def f(d):
            ms = d["matchs"]
            if not -len(ms) <= index < len(ms):
                raise LookupError("Ce match n'existe plus.")
            m = ms[index]
            if guid is not None and m["guid"] != guid:
                raise LookupError("La liste a changé entre-temps : réessaie.")
            if not self.mode(m["mode"])[1] or m["resultat"] not in ("V", "D", "Q"):
                raise ValueError("Le MMR ne se note que sur un match classé compté.")
            e = self._saisie_du_match(ms, m)
            if valeur is None:
                if e:
                    d["mmr"].remove(e)
            elif e:
                e["valeur"] = valeur
            else:
                date = (datetime.fromisoformat(m["date"]) + timedelta(seconds=1)).isoformat(timespec="seconds")
                d["mmr"].append({"date": date, "mode": m["mode"], "valeur": valeur})
                d["mmr"].sort(key=lambda x: x["date"])
            return m
        return self._modifier(f)

    def corriger(self, resultat, index=-1, guid=None):
        """Change le resultat d'un match (le dernier par defaut) : V, D ou X (ignore)."""
        resultat = {"IGNORER": "X", "IGNORÉ": "X"}.get(str(resultat).upper(), str(resultat).upper())
        if resultat not in ("V", "D", "X"):
            raise ValueError("Résultat attendu : V, D ou ignorer.")

        def f(d):
            ms = d["matchs"]
            if not ms:
                raise LookupError("Aucun match.")
            if not -len(ms) <= index < len(ms):
                raise LookupError("Ce match n'existe plus.")
            m = ms[index]
            if guid is not None and m["guid"] != guid:
                raise LookupError("La liste a changé entre-temps : réessaie.")
            m["resultat"] = resultat
            return m
        return self._modifier(f)

    def nommer(self, pid, nom, classe):
        nom = str(nom).strip()
        if not nom or len(nom) > 40:
            raise ValueError("Le nom doit faire entre 1 et 40 caractères.")

        def f(d):
            d["modes"][str(int(pid))] = {"nom": nom, "classe": bool(classe)}
        self._modifier(f)

    def definir_joueur(self, pseudo):
        """Enregistre le pseudo et complete les matchs non reconnus. Retourne leur nombre."""
        pseudo = str(pseudo).strip()
        if not pseudo or len(pseudo) > 64:
            raise ValueError("Pseudo vide ou trop long.")

        def f(d):
            d["joueur"] = pseudo
            n = 0
            for m in d["matchs"]:
                me = find_me(m["joueurs"], [pseudo]) if m["resultat"] == "?" else None
                if me and m.get("vainqueur") in (0, 1):
                    m["resultat"], n = ("V" if me["equipe"] == m["vainqueur"] else "D"), n + 1
            return n
        return self._modifier(f)


# ---------- rangs ----------
class Rangs:
    """Seuils de MMR par rang et division (rangs.json), relus des que le fichier change."""
    NB = 22  # Bronze I ... Grand Champion III (4 divisions chacun), puis Supersonic Legend

    def __init__(self, path=None):
        self.path = Path(path or RANGS_PATH)
        self.saison, self.modes, self.erreur, self.signature = "", {}, None, ()
        self.images = {}  # numero du rang (0 a 21) -> fichier, depuis le dossier rangs/ (facultatif)

    def recharger_si_modifie(self):
        """Retourne une signature : elle change quand les seuils ou les images changent."""
        try:
            st = self.path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig != self.signature:
            self._charger(sig)
            self.signature = sig
        images = {}
        try:
            for f in sorted(self.path.with_name("rangs").iterdir()):
                m = re.fullmatch(r"([1-9]|1\d|2[0-2])\.(png|webp)", f.name.lower())
                if m:
                    images.setdefault(int(m[1]) - 1, (f, f.stat().st_mtime_ns))
        except OSError:
            pass  # pas de dossier : la page dessine ses propres insignes
        self.images = images
        return sig, tuple(sorted((i, str(f), t) for i, (f, t) in images.items()))

    def _charger(self, sig):
        self.saison, self.modes, self.erreur = "", {}, None
        if sig is None:
            return  # sans fichier : pas de rangs, le reste fonctionne
        try:
            lu = json.loads(self.path.read_text(encoding="utf-8-sig"))
            modes = lu["modes"].items()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            self.erreur = f"{self.path.name} est illisible ({e}) : les rangs ne sont pas affichés."
            return
        self.saison = str(lu.get("saison") or "")
        faux = []
        for pid, m in modes:
            try:
                self.modes[int(pid)] = self._paliers(m["seuils"])
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                faux.append(f"mode {pid} : {e}")
        if faux:
            self.erreur = f"Erreur dans {self.path.name}, rangs non affichés pour :\n" + "\n".join(faux)

    def _paliers(self, seuils):
        """[(seuil, numero du rang, nom, division)] par MMR croissant. Leve ValueError si incoherent."""
        if len(seuils) != self.NB:
            raise ValueError(f"{self.NB} rangs attendus, {len(seuils)} trouvés")
        out = []
        for i, (nom, vals) in enumerate(seuils.items()):
            n = 1 if i == self.NB - 1 else 4
            if not isinstance(vals, list) or len(vals) != n or any(type(v) is not int for v in vals):
                raise ValueError(f"{nom} : {n} nombre(s) entier(s) attendu(s)")
            for d, v in enumerate(vals, 1):
                if out and v <= out[-1][0]:
                    raise ValueError(f"{nom} : {v} devrait être supérieur à {out[-1][0]}")
                out.append((v, i, nom, d if n == 4 else None))
        return out

    def rang(self, mode, mmr):
        """Rang et division pour ce MMR, et ce qu'il manque pour la suite. None si le mode n'a pas de seuils."""
        paliers = self.modes.get(mode)
        if not paliers or mmr is None:
            return None
        k = max((j for j, p in enumerate(paliers) if p[0] <= mmr), default=0)
        seuil, i, nom, div = paliers[k]
        r = {"i": i, "nom": nom, "div": div, "seuil": seuil, "division": None, "rang": None}
        if k + 1 < len(paliers):
            r["division"] = self._cible(paliers[k + 1], mmr)
            r["rang"] = self._cible(next(p for p in paliers if p[1] == i + 1), mmr)
        return r

    @staticmethod
    def _cible(palier, mmr):
        seuil, i, nom, div = palier
        return {"i": i, "nom": nom, "div": div, "seuil": seuil, "manque": seuil - mmr}


# ---------- Steam / configuration du jeu ----------
def reg(path, name, root=None):
    if not winreg:
        return None
    try:
        with winreg.OpenKey(root or winreg.HKEY_CURRENT_USER, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def steam_identity():
    """(steamid64, pseudo) du compte Steam actif, None si inconnu."""
    root = reg(r"Software\Valve\Steam", "SteamPath")
    active = reg(r"Software\Valve\Steam\ActiveProcess", "ActiveUser")
    sid = str(STEAM64_BASE + active) if active else None
    name = None
    if root:
        try:
            txt = (Path(root) / "config/loginusers.vdf").read_text(encoding="utf-8", errors="replace")
        except OSError:
            txt = ""
        for uid, body in re.findall(r'"(\d{17})"\s*\{(.*?)\}', txt, re.S):
            recent = re.search(r'"MostRecent"\s*"1"', body, re.I)
            if uid == sid or (sid is None and recent):
                sid = uid
                m = re.search(r'"PersonaName"\s*"([^"]*)"', body)
                name = m and m.group(1)
                break
    return sid, name


def find_game():
    root = reg(r"Software\Valve\Steam", "SteamPath")
    if not root:
        return None
    libs = [root]
    try:
        txt = (Path(root) / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
        libs += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s*"([^"]+)"', txt)]
    except OSError:
        pass
    for lib in libs:
        p = Path(lib) / "steamapps/common/rocketleague/TAGame/Config"
        if p.is_dir():
            return p
    return None


def patch_ini(text):
    """Retourne le texte avec la Stats API activee (inchange si elle l'est deja)."""
    section = "[TAGame.MatchStatsExporter_TA]"
    want = {"PacketSendRate": "5", "Port": str(PORT)}
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.strip().lower() == section.lower()), None)
    if start is None:
        lines += ([""] if lines else []) + [section] + [f"{k}={v}" for k, v in want.items()]
        return nl.join(lines) + nl
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    changed = False
    for k, v in want.items():
        for i in range(start + 1, end):
            key, eq, val = lines[i].partition("=")
            if eq and key.strip().lower() == k.lower():
                try:
                    ok = float(val) > 0 if k == "PacketSendRate" else int(val) == PORT
                except ValueError:
                    ok = False
                if not ok:
                    lines[i], changed = f"{k}={v}", True
                break
        else:
            lines.insert(start + 1, f"{k}={v}")
            end += 1
            changed = True
    return nl.join(lines) + nl if changed else text


def etat_stats_api(folder=None):
    """'introuvable', None si la Stats API est deja activee, sinon le fichier .ini a modifier."""
    folder = folder or find_game()
    if not folder:
        return "introuvable"
    ini = folder / "TAStatsAPI.ini"
    if not ini.exists():
        ini = folder / "DefaultStatsAPI.ini"
    try:
        raw = ini.read_bytes() if ini.exists() else b""
    except OSError:
        return None  # illisible : on ne propose pas d'y toucher
    enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig" if raw[:3] == b"\xef\xbb\xbf" else "latin-1"
    old = raw.decode(enc)
    return None if patch_ini(old) == old else ini


def activer_stats_api(ini):
    """Active la Stats API dans ce fichier, apres en avoir fait une copie .bak. Leve OSError."""
    ini = Path(ini)
    raw = ini.read_bytes() if ini.exists() else b""
    enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig" if raw[:3] == b"\xef\xbb\xbf" else "latin-1"
    if ini.exists() and not Path(str(ini) + ".bak").exists():
        shutil.copy2(ini, str(ini) + ".bak")
    ini.write_bytes(patch_ini(raw.decode(enc)).encode(enc))


def check_config():
    """Version terminal : propose d'activer la Stats API."""
    ini = etat_stats_api()
    if ini == "introuvable":
        print("Installation Steam de Rocket League introuvable : configuration à faire à la main.")
    if not isinstance(ini, Path):
        return
    print(f"La Stats API n'est pas activée dans :\n  {ini}")
    try:
        rep = input("L'activer maintenant ? (une copie .bak est faite) [o/n] ")
    except (EOFError, RuntimeError):  # lance sans terminal
        return
    if rep.strip().lower() not in ("o", "oui", "y"):
        return
    try:
        activer_stats_api(ini)
        print("C'est fait. Si Rocket League est ouvert, relance-le.")
    except OSError as e:
        print(f"Écriture impossible ({e}). Relance ce script en administrateur.")


def game_running():
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq RocketLeague.exe", "/NH"],
                             capture_output=True, timeout=10).stdout
        return b"rocketleague" in out.lower()
    except (OSError, subprocess.SubprocessError):
        return True  # dans le doute, on ne clot pas la session


# ---------- flux JSON ----------
class Frames:
    """Decoupe un flux TCP de JSON concatenes."""
    def __init__(self):
        self.buf, self.utf8, self.dec = "", codecs.getincrementaldecoder("utf-8")("replace"), json.JSONDecoder()

    def feed(self, chunk):
        self.buf += self.utf8.decode(chunk)
        while True:
            i = self.buf.find("{")
            if i < 0:
                self.buf = ""
                return
            try:
                obj, end = self.dec.raw_decode(self.buf, i)
            except ValueError:
                self.buf = self.buf[i:] if len(self.buf) < 2_000_000 else ""
                return
            self.buf = self.buf[end:]
            if not isinstance(obj, dict):
                continue
            data = obj.get("Data") or {}
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except ValueError:
                    continue
            if isinstance(data, dict):
                yield obj.get("Event"), data


# ---------- suivi d'un match ----------
def find_me(players, ident):
    ids = [str(i).lower() for i in ident if i]
    for i in ids:
        for p in players:
            if i in (str(p["id"]).lower(), str(p["nom"]).lower()):
                return p
    return None


class Tracker:
    def __init__(self, store, ident, log=print):
        """ident : liste de pseudos/identifiants, ou fonction qui la renvoie (relue a chaque match)."""
        self.store, self.ident, self.log = store, ident, log
        self.cur = None
        self.lock = threading.Lock()  # l'interface lit le match en cours depuis un autre fil

    def identite(self):
        return self.ident() if callable(self.ident) else self.ident

    def handle(self, ev, d):
        with self.lock:
            self._handle(ev, d)

    def _handle(self, ev, d):
        guid = d.get("MatchGuid")
        if not guid:
            return
        c = self.cur
        if c and c["guid"] != guid:
            self.quit()
            c = None
        if c and c["ended"] and ev == "RoundStarted":
            c = None  # meme identifiant mais nouvelle partie
        if c is None:
            if ev == "MatchDestroyed":
                return
            c = self.cur = {"guid": guid, "started": False, "ended": False, "mode": None,
                            "score": [0, 0], "joueurs": {}, "vainqueur": None, "temps": None,
                            "prolongation": False}
        if c["ended"]:
            if ev == "MatchDestroyed":
                self.cur = None
            return
        if ev == "UpdateState":
            self.update(c, d)
        elif ev in ("RoundStarted", "ClockUpdatedSeconds"):
            c["started"] = True
        elif ev == "MatchEnded":
            w = d.get("WinnerTeamNum")
            self.finish(w if w in (0, 1) else c["vainqueur"])
        elif ev == "MatchDestroyed":
            self.quit()

    def update(self, c, d):
        g = d.get("Game") or {}
        if g.get("PlaylistId") is not None:
            c["mode"] = g["PlaylistId"]
        if isinstance(g.get("TimeSeconds"), (int, float)):
            c["temps"] = g["TimeSeconds"]
        c["prolongation"] = bool(g.get("bOvertime"))
        for t in g.get("Teams") or []:
            if t.get("TeamNum") in (0, 1):
                c["score"][t["TeamNum"]] = t.get("Score", 0)
        if g.get("bHasWinner"):
            named = [t.get("TeamNum") for t in g.get("Teams") or [] if t.get("Name") == g.get("Winner")]
            if len(named) == 1:
                c["vainqueur"] = named[0]
        for p in d.get("Players") or []:
            if p.get("TeamNum") not in (0, 1):
                continue
            parts = str(p.get("PrimaryId", "")).split("|")
            uid = parts[1] if len(parts) > 1 else parts[0]
            nom = p.get("Name", "?")
            # les bots partagent tous l'id 0 : on les distingue par leur nom
            c["joueurs"][uid if uid not in ("", "0") else "bot:" + nom] = {
                "nom": nom, "id": uid, "equipe": p["TeamNum"],
                "buts": p.get("Goals", 0), "passes": p.get("Assists", 0), "arrets": p.get("Saves", 0),
                # None si le jeu ne les envoie pas : affiches « – » plutot que 0
                "score": p.get("Score"), "tirs": p.get("Shots"), "demos": p.get("Demos")}

    def quit(self):
        c = self.cur
        if c and not c["ended"]:
            if c["vainqueur"] is not None:
                self.finish(c["vainqueur"])
            elif c["started"]:
                self.finish(None)
        self.cur = None

    def en_cours(self):
        """Match en cours, vu par le joueur : {mode, nom, moi, eux, reconnu, temps, prolongation}."""
        with self.lock:
            c = self.cur
            if not c or c["ended"]:
                return None
            players = list(c["joueurs"].values())
            score, mode = list(c["score"]), c["mode"]
            temps, prolong = c["temps"], c["prolongation"]
        me = find_me(players, self.identite())
        a, b = score if not me or me["equipe"] == 0 else score[::-1]
        return {"mode": mode, "nom": self.store.mode(mode)[0] if mode is not None else "Match",
                "moi": a, "eux": b, "reconnu": me is not None, "temps": temps, "prolongation": prolong}

    def finish(self, winner):
        c = self.cur
        c["ended"] = True
        players = list(c["joueurs"].values())
        me = find_me(players, self.identite())
        res = "Q" if winner is None else "?" if me is None else "V" if me["equipe"] == winner else "D"
        ok = self.store.add({"guid": c["guid"], "date": maintenant(),
                             "mode": c["mode"], "resultat": res, "vainqueur": winner,
                             "score": c["score"], "joueurs": players})
        label = {"V": "VICTOIRE", "D": "DÉFAITE", "Q": "QUITTÉ", "?": "JOUEUR NON RECONNU"}[res]
        a, b = c["score"] if not me or me["equipe"] == 0 else c["score"][::-1]
        mmr = self.store.mmr(c["mode"])
        self.log(f"{datetime.now():%H:%M}  {self.store.mode(c['mode'])[0]:<18} {label}  {a}-{b}"
                 + (f"   MMR {mmr}" if mmr else ""))
        if not ok:
            self.log(f"  {self.store.path.name} est illisible : match gardé en mémoire, "
                     "il sera enregistré dès que le fichier sera réparé.")
        if res == "?":
            self.log("  Joueurs : " + ", ".join(p["nom"] for p in players))
            self.log('  Lance : python rl_tracker.py moi "TonPseudo" (les matchs passés seront complétés)')


# ---------- bilans ----------
def jour(dt):
    return (dt - timedelta(hours=HEURE_BASCULE)).date()


def debut_jour(day):
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=HEURE_BASCULE)


def compte(classe, res):
    """(V, D, quittes). Quitter un match classe compte comme une defaite ; en casual on l'ignore."""
    q = res.count("Q")
    return res.count("V"), res.count("D") + (q if classe else 0), q


def bilan(store, matches):
    """Lignes par mode, le plus joue d'abord."""
    rows = {}
    for m in matches:
        if m["resultat"] in ("V", "D", "Q"):
            rows.setdefault(m["mode"], []).append(m["resultat"])
    out = []
    for mode, r in sorted(rows.items(), key=lambda x: -len(x[1])):
        nom, classe = store.mode(mode)
        v, d, q = compte(classe, r)
        out.append({"mode": mode, "nom": nom, "classe": classe, "v": v, "d": d, "q": q,
                    "pct": round(100 * v / (v + d)) if v + d else None})
    return out


def ligne_session(store, matches):
    """Ex. : Session 4V 2D 67 % | 2v2 classe 3V 1D 75 % | 3v3 classe 1V 1D 50 %"""
    rows = {}
    for m in reversed(matches):  # le mode joue en dernier d'abord
        rows.setdefault(m["mode"], []).append(m["resultat"])
    parts, tv, td = [], 0, 0
    for mode, res in rows.items():
        nom, classe = store.mode(mode)
        v, d, _ = compte(classe, res)
        if v + d:
            parts.append(f"{nom} {v}V {d}D {100 * v / (v + d):.0f} %")
            tv, td = tv + v, td + d
    if not parts:
        return "Session : aucun match"
    if len(parts) > 1:
        parts.insert(0, f"{tv}V {td}D {100 * tv / (tv + td):.0f} %")
    return "Session : " + " | ".join(parts)


class Console:
    """Affichage avec une derniere ligne reecrite sur place."""
    def __init__(self):
        self.live, self.shown = sys.stdout.isatty(), ""
        self.lock = threading.Lock()

    def clear(self):
        if self.shown:
            print("\r" + " " * len(self.shown) + "\r", end="", flush=True)
            self.shown = ""

    def log(self, txt=""):
        with self.lock:
            self.clear()
            print(txt, flush=True)

    def status(self, txt):
        txt = txt[:max(10, shutil.get_terminal_size().columns - 1)]  # sur 2 lignes, \r ne marcherait plus
        with self.lock:
            if self.live and txt != self.shown:
                self.clear()
                print(txt, end="", flush=True)
                self.shown = txt


def report(store, matches, title, actuel=True):
    out = ["", f"=== {title} ==="]
    rows = bilan(store, matches)
    if not rows:
        out.append("Aucun match.")
    else:
        out.append(f"{'Mode':<20}{'V':>4}{'D':>4}{'Ratio':>8}{'+/-':>7}{'MMR':>7}".rstrip())
        tv = td = 0
        for r in rows:
            nom, classe, v, d, q = r["nom"], r["classe"], r["v"], r["d"], r["q"]
            tv, td = tv + v, td + d
            pct = f"{r['pct']} %" if v + d else "-"
            mmr = f"{(v - d) * store.gain(r['mode'])[0]:+.0f}" if classe else ""
            now = store.mmr(r["mode"]) if classe and actuel else ""
            note = f"   ({q} quitté{'s' if q > 1 else ''}{', compté en D' if classe else ', non compté'})" if q else ""
            out.append(f"{nom:<20}{v:>4}{d:>4}{pct:>8}{mmr:>7}{now:>7}{note}".rstrip())
        if len(rows) > 1 and tv + td:
            out.append(f"{'Total':<20}{tv:>4}{td:>4}{100 * tv / (tv + td):>6.0f} %")
    n = sum(m["resultat"] == "?" for m in matches)
    if n:
        out.append(f"{n} match(s) sans joueur reconnu : voir la commande « moi ».")
    return "\n".join(out)


def period(store, what):
    today = jour(datetime.now())
    ms = [(jour(datetime.fromisoformat(m["date"])), m) for m in store.data["matchs"]]
    if what == "tout":
        return [m for _, m in ms], "Depuis le début"
    if what == "semaine":
        return [m for d, m in ms if d > today - timedelta(days=7)], "7 derniers jours"
    if what == "jour":
        day = today
    elif what == "hier":
        day = today - timedelta(days=1)
    else:
        try:
            day = datetime.strptime(what, "%Y-%m-%d").date()
        except ValueError:
            sys.exit(__doc__)
    return [m for d, m in ms if d == day], f"Journée du {day:%d/%m/%Y}"


# ---------- une seule instance ----------
def lock_path():
    return DB_PATH.with_suffix(".lock")


def verrouiller(f):
    """Verrou de fichier, libere par le systeme des que le processus s'arrete, meme brutalement."""
    try:
        if msvcrt:
            f.seek(1_000_000)  # loin du contenu : sous Windows la zone verrouillee est illisible
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def ecrire_verrou(f, port=None):
    """Le fichier de verrou contient 'pid' ou 'pid port' (port de l'interface)."""
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}" + (f" {port}" if port else ""))
    f.flush()


def lire_verrou(f):
    f.seek(0)
    parts = f.read().split()
    pid = parts[0] if parts and parts[0].isdigit() else ""
    port = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    return pid, port


def touche_f(secondes):
    """True si F est presse avant la fin du delai."""
    fin = time.monotonic() + secondes
    while msvcrt and time.monotonic() < fin:
        if msvcrt.kbhit() and msvcrt.getwch().lower() == "f":
            return True
        time.sleep(0.1)
    return False


def demander(texte):
    """Question Oui/Non dans une boite Windows (lance sans terminal). False ailleurs."""
    try:
        import ctypes
        return ctypes.windll.user32.MessageBoxW(None, texte, "Suivi Rocket League", 0x4 | 0x20 | 0x40000) == 6
    except (ImportError, AttributeError, OSError):
        return False


def prevenir(texte):
    """Message d'erreur dans une boite Windows ; dans le terminal sinon."""
    print(texte)
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texte, "Suivi Rocket League", 0x10 | 0x40000)
    except (ImportError, AttributeError, OSError):
        pass


def interface_vivante(port, pid):
    """True si l'interface du suivi `pid` repond sur ce port (et pas un autre programme)."""
    try:
        cx = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        cx.request("GET", "/api/ping", headers={"Host": f"127.0.0.1:{port}"})
        r = cx.getresponse()
        rep = json.loads(r.read() or b"{}") if r.status == 200 else {}
        cx.close()
        return rep.get("app") == "rl_tracker" and str(rep.get("pid")) == str(pid)
    except (OSError, ValueError, http.client.HTTPException):
        return False


def instance_unique(console=True, fenetre=True):
    f = open(lock_path(), "a+", encoding="ascii")
    if not verrouiller(f):
        pid, port = lire_verrou(f)
        if not console and port and interface_vivante(port, pid):
            print(f"Le suivi tourne déjà : interface sur http://127.0.0.1:{port}/")
            if fenetre:
                ouvrir_fenetre(f"http://127.0.0.1:{port}/")
            sys.exit(3)
        print(f"Le suivi tourne déjà (processus {pid or 'inconnu'}).")
        if console:
            print("Appuie sur F dans les 10 secondes pour l'arrêter et le remplacer par celui-ci.")
            remplacer = pid.isdigit() and touche_f(10)
        else:
            remplacer = pid.isdigit() and demander(
                "Un suivi tourne déjà, mais sans fenêtre (dans un terminal, ou bloqué).\n\n"
                "L'arrêter et le remplacer par celui-ci ?")
        if not remplacer:
            sys.exit(3)
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError as e:
            print(f"Arrêt impossible : {e}")
        for _ in range(30):
            if verrouiller(f):
                break
            time.sleep(0.1)
        else:
            print("L'ancien suivi ne s'est pas arrêté.")
            sys.exit(1)
    ecrire_verrou(f)
    return f


# ---------- boucle principale ----------
class Suivi:
    """Connexion au jeu, session en cours, et etat montre par l'interface."""
    def __init__(self, store, steam=(None, None), ui=None, jeu_ouvert=game_running, pause=2.0):
        self.store, (self.sid, self.nom_steam) = store, steam
        self.ui = ui or Console()
        self.rangs = Rangs()
        self.jeu_ouvert, self.pause = jeu_ouvert, pause
        self.tracker = Tracker(store, self.identite, self.ui.log)
        self.session, self.session_finie = maintenant(), False
        self.seen = self.connecte = False
        self.stop = threading.Event()
        self.config = None          # Stats API : None (ok), "introuvable" ou chemin du .ini a modifier
        # arret quand la fenetre est fermee (active seulement quand le suivi a ouvert sa fenetre)
        self.arret_auto = False
        self.delai_fermeture = 8.0     # laisse le temps a un rechargement de la page de revenir
        self.delai_ouverture = 120.0   # la fenetre ne s'est jamais connectee
        self.delai_silence = 300.0     # Chrome ralentit les fenetres reduites a 1 appel par minute
        self._depart = time.monotonic()
        self._page = self._fermee = None
        self._vu = 0.0
        self._cache = (None, None)

    def identite(self):
        return [self.store.data["joueur"], self.sid, self.nom_steam]

    def matchs_session(self):
        return [m for m in self.store.data["matchs"] if m["date"] >= self.session]

    def page_vue(self):
        t = time.monotonic()
        if self._fermee is None or t - self._fermee > 1.0:  # pas une reponse partie avant la fermeture
            self._page, self._fermee = t, None

    def page_fermee(self):
        self._fermee = time.monotonic()

    def verifier_fenetre(self):
        """Arrete le suivi si sa fenetre a ete fermee."""
        if not self.arret_auto or self.stop.is_set():
            return
        t, raison = time.monotonic(), None
        if self._fermee is not None and t - self._fermee > self.delai_fermeture:
            raison = "Fenêtre fermée : arrêt du suivi."
        elif self._page is None and t - self._depart > self.delai_ouverture:
            raison = "La fenêtre ne s'est pas ouverte : arrêt du suivi."
        elif self._page is not None and t - self._page > self.delai_silence:
            raison = "Plus de nouvelles de la fenêtre : arrêt du suivi."
        if raison:
            self.ui.log(raison)
            self.stop.set()

    def refresh(self):
        """Met a jour la ligne de session, y compris apres une correction dans une autre fenetre."""
        if time.monotonic() - self._vu < 0.5:
            return
        self._vu = time.monotonic()
        try:
            self.store.recharger_si_modifie()
        except OSError:
            return  # fichier en cours d'edition : on reessaiera
        self.ui.status(ligne_session(self.store, self.matchs_session()))

    def summary(self):
        self.store.recharger_si_modifie()
        ms = self.matchs_session()
        if ms:
            self.ui.log(report(self.store, ms, "Session"))
            day, title = period(self.store, "jour")
            if len(day) > len(ms):
                self.ui.log(report(self.store, day, title))
            self.ui.log()

    def boucle(self):
        while not self.stop.is_set():
            self.verifier_fenetre()
            if self.stop.is_set():
                break
            try:
                sock = socket.create_connection((HOST, PORT), timeout=1)
            except OSError:
                # le socket peut se fermer entre deux matchs : seule la fermeture du jeu clot la session
                if self.seen and not self.jeu_ouvert():
                    with self.tracker.lock:
                        self.tracker.quit()
                    self.summary()
                    # on garde la session affichee : c'est le moment ou on lit le bilan
                    self.seen, self.session_finie = False, True
                    self.ui.log("Jeu fermé. Le bilan reste affiché jusqu'à la prochaine session.")
                if self.seen or self.session_finie:
                    self.refresh()
                self.stop.wait(self.pause)
                continue
            if self.session_finie:
                self.session, self.session_finie = maintenant(), False
                self.ui.log("Nouvelle session.")
            if not self.seen:
                self.ui.log("Connecté à Rocket League.")
            self.seen = self.connecte = True
            frames = Frames()
            with sock:
                while not self.stop.is_set():
                    self.verifier_fenetre()
                    self.refresh()
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    for ev, data in frames.feed(chunk):
                        self.tracker.handle(ev, data)
            self.connecte = False
            self.stop.wait(min(1.0, self.pause))

    # --- etat pour l'interface ---
    def etat(self, deja=None):
        """Tout ce qu'affiche la page. Si rien n'a change depuis `deja`, juste {inchange}."""
        en_cours = self.tracker.en_cours()  # hors du verrou du Store : pas d'interblocage
        with self.store.lock:
            self.store.recharger_si_modifie()
            today = jour(datetime.now())
            cle = (self.store.generation, self.session, today, self.rangs.recharger_si_modifie())
            if self._cache[0] != cle:
                self._cache = (cle, self._donnees(today))
            donnees = self._cache[1]
            direct = {"connecte": self.connecte, "jeu": self.seen, "session_finie": self.session_finie,
                      "en_cours": en_cours, "erreur": self.store.erreur,
                      "erreur_rangs": self.rangs.erreur,
                      "config": None if self.config is None else
                      "introuvable" if self.config == "introuvable" else str(self.config),
                      "en_attente": len(self.store.en_attente)}
        h = hashlib.md5(json.dumps([cle, direct], default=str).encode()).hexdigest()[:16]
        if deja == h:
            return {"inchange": True, "h": h}
        return {"h": h, **direct, **donnees}

    def _donnees(self, today):
        s = self.store
        ms = s.data["matchs"]
        debuts = {"session": self.session,
                  "jour": debut_jour(today).isoformat(timespec="seconds"),
                  "semaine": debut_jour(today - timedelta(days=6)).isoformat(timespec="seconds"),
                  "tout": ""}
        def rang(mode):
            actuel = s.mmr_actuel(mode)
            return self.rangs.rang(mode, actuel[0]) if actuel else None

        courbes_pts = {mode: s.courbe(mode) for mode in {e["mode"] for e in s.data["mmr"]}}
        tableaux = {}
        for p, debut in debuts.items():
            rows = bilan(s, [m for m in ms if m["date"] >= debut])
            for r in rows:
                r["pm"], r["pm_exact"] = None, False
                if r["classe"]:
                    var = s.variation(r["mode"], debut, courbes_pts.get(r["mode"], []))
                    if var:
                        r["pm"], r["pm_exact"] = var
                r["mmr"] = s.mmr(r["mode"]) if r["classe"] else ""
                r["rang"] = rang(r["mode"]) if r["classe"] else None
            tableaux[p] = rows
        mmr_match = {(p["g"], p["t"]): (round(p["v"]), p["saisi"])
                     for pts in courbes_pts.values() for p in pts if "g" in p}
        ident = self.identite()
        liste = []
        for i in range(len(ms) - 1, max(-1, len(ms) - 1 - MATCHS_ENVOYES), -1):
            m = ms[i]
            joueurs = m.get("joueurs") or []
            me = find_me(joueurs, ident)
            sc = list(m.get("score") or [0, 0])
            a, b = sc if not me or me["equipe"] == 0 else sc[::-1]
            liste.append({"i": i, "guid": m["guid"], "date": m["date"], "nom": s.mode(m["mode"])[0],
                          "classe": s.mode(m["mode"])[1], "res": m["resultat"], "moi": a, "eux": b,
                          "reconnu": me is not None,
                          "mmr": mmr_match.get((m["guid"], m["date"]), (None, False)),
                          "score": sc,
                          # absents des matchs enregistres avant l'ajout du tableau des scores
                          "joueurs": [{"nom": p["nom"], "equipe": p["equipe"], "moi": p is me,
                                       **{k: p.get(k) for k in ("score", "buts", "passes", "arrets", "tirs", "demos")}}
                                      for p in joueurs], "vainqueur": m.get("vainqueur")})
        courbes = []
        for mode in sorted({e["mode"] for e in s.data["mmr"]}):
            g, mesure = s.gain(mode)
            courbes.append({"mode": mode, "nom": s.mode(mode)[0], "gain": round(g, 1), "mesure": mesure,
                            "actuel": s.mmr(mode), "rang": rang(mode), "points": courbes_pts[mode]})
        candidats = {}
        for m in ms:
            if m["resultat"] == "?":
                for p in m.get("joueurs") or []:
                    if not str(p.get("id", "")).startswith("bot:") and p.get("id") not in ("", "0"):
                        candidats[p["nom"]] = candidats.get(p["nom"], 0) + 1
        nom = s.data["joueur"] or self.nom_steam or self.sid
        return {
            "debuts": debuts, "tableaux": tableaux, "matchs": liste, "total_matchs": len(ms),
            "courbes": courbes, "saison": self.rangs.saison,
            "images_rangs": {str(i): f"/rangs/{i}?v={t}" for i, (_, t) in self.rangs.images.items()},
            "modes_classes": [{"id": i, "nom": s.mode(i)[0]} for i in s.modes_classes()],
            "inconnus": [{"id": k, "n": v} for k, v in sorted(s.modes_inconnus().items())],
            "joueur": {"nom": nom, "saisi": bool(s.data["joueur"])},
            "non_reconnus": sum(m["resultat"] == "?" for m in ms),
            "candidats": [{"nom": k, "n": v} for k, v in
                          sorted(candidats.items(), key=lambda x: (-x[1], x[0].lower()))[:12]],
        }

    # --- actions de l'interface (memes methodes que les commandes du terminal) ---
    ACTIONS = ("mmr", "mmr_match", "corriger", "nommer", "moi", "activer_api", "fermer")

    def action(self, nom, corps):
        s = self.store
        if nom == "mmr":
            mode = int(corps["mode"])
            avant = s.saisir_mmr(mode, corps["valeur"])
            self.ui.log(f"Interface : MMR {s.mode(mode)[0]} = {int(corps['valeur'])}")
            return "MMR enregistré" + (f" (l'outil estimait {avant})" if avant else "")
        if nom == "mmr_match":
            v = corps["valeur"]
            m = s.mmr_apres_match(None if v in (None, "") else v, int(corps["index"]), corps.get("guid"))
            self.ui.log(f"Interface : MMR après le match de {m['date'][11:16]} = {v if v not in (None, '') else 'retiré'}")
            return "MMR du match enregistré" if v not in (None, "") else "MMR du match retiré"
        if nom == "corriger":
            m = s.corriger(corps["resultat"], int(corps["index"]), corps.get("guid"))
            self.ui.log(f"Interface : match de {m['date'][11:16]} corrigé en {m['resultat']}")
            return "Match corrigé"
        if nom == "nommer":
            s.nommer(int(corps["id"]), corps["nom"], bool(corps.get("classe")))
            return "Mode nommé"
        if nom == "moi":
            n = s.definir_joueur(corps["pseudo"])
            self.ui.log(f"Interface : joueur = {s.data['joueur']}, {n} match(s) complété(s)")
            return f"Joueur enregistré, {n} match(s) complété(s)"
        if nom == "activer_api":
            if not isinstance(self.config, Path):
                return "La Stats API est déjà activée"
            try:
                activer_stats_api(self.config)
            except OSError as e:
                raise OSError(f"{e}. Lance le suivi en administrateur, ou modifie le fichier à la main (voir README)") from None
            self.ui.log(f"Stats API activée dans {self.config}")
            self.config = None
            return "Stats API activée. Si Rocket League est ouvert, relance-le."
        if nom == "fermer":
            self.page_fermee()
            return "ok"
        raise ValueError("Action inconnue.")


# ---------- interface web ----------
class Interface(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows : sinon un second serveur pourrait prendre le meme port
    daemon_threads = True
    request_queue_size = 64  # la page demande plusieurs images d'un coup

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)  # sans getfqdn(), lent sous Windows
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


class Pages(BaseHTTPRequestHandler):
    server_version = "rl_tracker"
    CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
           "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
           "frame-ancestors 'none'")

    def log_message(self, *args):
        pass

    def _hotes(self):
        port = self.server.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _autorise(self):
        """Refuse les pages d'autres sites (Origin) et le DNS rebinding (Host)."""
        hotes = self._hotes()
        if self.headers.get("Host", "") not in hotes:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {"http://" + h for h in hotes}

    def _envoyer(self, code, corps, type_="application/json; charset=utf-8", cache="no-store"):
        if not isinstance(corps, bytes):
            corps = json.dumps(corps, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if type_.startswith("text/html"):
            self.send_header("Content-Security-Policy", self.CSP)
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        if not self._autorise():
            return self._envoyer(403, {"erreur": "Accès refusé."})
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html"):
            try:
                return self._envoyer(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                return self._envoyer(500, {"erreur": f"{PAGE.name} introuvable."})
        if url.path.startswith("/rangs/"):
            # le numero est cherche dans la liste des images connues : aucun chemin ne vient de l'URL
            f = {str(i): f for i, (f, _) in self.server.suivi.rangs.images.items()}.get(url.path[7:])
            try:
                if f:
                    return self._envoyer(200, f.read_bytes(), f"image/{f.suffix[1:].lower()}", "private, max-age=86400")
            except OSError:
                pass
            return self._envoyer(404, {"erreur": "Image introuvable."})
        if url.path == "/api/ping":
            return self._envoyer(200, {"app": "rl_tracker", "pid": os.getpid()})
        if url.path == "/api/etat":
            h = (parse_qs(url.query).get("h") or [None])[0]
            self.server.suivi.page_vue()
            try:
                return self._envoyer(200, self.server.suivi.etat(h))
            except OSError as e:
                return self._envoyer(503, {"erreur": f"Lecture impossible : {e}"})
        self._envoyer(404, {"erreur": "Introuvable."})

    def do_POST(self):
        if not self._autorise():
            return self._envoyer(403, {"erreur": "Accès refusé."})
        # exiger du JSON : un formulaire d'un autre site ne peut pas en envoyer sans autorisation CORS
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self._envoyer(415, {"erreur": "JSON attendu."})
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if not 0 < n <= 10_000:
            return self._envoyer(413, {"erreur": "Requête trop grosse ou vide."})
        try:
            corps = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(corps, dict):
                raise ValueError
        except ValueError:
            return self._envoyer(400, {"erreur": "JSON invalide."})
        url = urlsplit(self.path)
        if url.path[5:] not in Suivi.ACTIONS or not url.path.startswith("/api/"):
            return self._envoyer(404, {"erreur": "Introuvable."})
        try:
            msg = self.server.suivi.action(url.path[5:], corps)
        except Illisible as e:
            return self._envoyer(409, {"erreur": str(e)})
        except KeyError as e:
            return self._envoyer(400, {"erreur": f"Champ manquant : {e.args[0]}"})
        except LookupError as e:
            return self._envoyer(409, {"erreur": e.args[0] if e.args else "Introuvable."})
        except (ValueError, TypeError) as e:
            return self._envoyer(400, {"erreur": str(e) or "Valeur invalide."})
        except OSError as e:
            return self._envoyer(503, {"erreur": f"Écriture impossible : {e}"})
        self._envoyer(200, {"ok": True, "message": msg})


def demarrer_interface(suivi, port=WEB_PORT):
    """Demarre le serveur web dans un fil. Essaie port, port+1... puis un port libre."""
    for p in [*range(port, port + 10), 0]:
        try:
            srv = Interface(("127.0.0.1", p), Pages)
        except OSError:
            continue
        srv.suivi = suivi
        threading.Thread(target=srv.serve_forever, daemon=True, name="interface").start()
        return srv
    return None


def navigateur():
    """Chemin de Chrome, sinon de Edge, pour une fenetre sans onglets (--app)."""
    for exe in ("chrome.exe", "msedge.exe"):
        for root in (getattr(winreg, "HKEY_CURRENT_USER", None), getattr(winreg, "HKEY_LOCAL_MACHINE", None)):
            if root is not None:
                p = reg(rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}", "", root)
                if p and Path(p).is_file():
                    return p
    for var, sous in (("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
                      ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
                      ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"),
                      ("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
                      ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe")):
        if os.environ.get(var) and (Path(os.environ[var]) / sous).is_file():
            return str(Path(os.environ[var]) / sous)
    return None


def ouvrir_fenetre(url):
    exe = navigateur()
    if exe:
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([exe, f"--app={url}", "--window-size=1180,900"], creationflags=flags,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(url)


def run(store, console=True, fenetre=True):
    verrou = instance_unique(console, fenetre)  # garder la reference : le verrou vit avec le fichier ouvert
    if console:
        check_config()
        config = None
    else:
        config = etat_stats_api()  # proposee dans la fenetre : il n'y a pas forcement de terminal
        if isinstance(config, Path):
            print(f"La Stats API n'est pas activée dans {config} : voir la fenêtre.")
    sid, name = steam_identity()
    print(f"Joueur : {store.data['joueur'] or name or sid or 'non détecté'}")
    if store.erreur:
        print(store.erreur)
        print("Les matchs joués seront gardés en mémoire jusqu'à ce que le fichier soit réparé.")
    elif store.data["matchs"]:
        for what in ("jour", "semaine"):
            print(report(store, *period(store, what)))
        print()
    suivi = Suivi(store, (sid, name))
    suivi.config = config
    if not console:
        srv = demarrer_interface(suivi)
        if srv:
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            ecrire_verrou(verrou, srv.server_address[1])
            print(f"Interface : {url}")
            if fenetre:
                suivi.arret_auto = True  # fermer la fenetre arrete le suivi
                ouvrir_fenetre(url)
        elif sys.stdin is None:
            prevenir("L'interface n'a pas pu démarrer. Lance « Lancer_suivi.bat --console ».")
            return
        else:
            print("Interface impossible à démarrer : suivi dans le terminal seulement.")
    print("En attente de Rocket League..." + (" (Ctrl+C pour le bilan et quitter)" if console else ""))
    try:
        suivi.boucle()
    except KeyboardInterrupt:
        pass
    suivi.summary()


def ouvrir_journal():
    """Lance sans terminal (pythonw) : les messages vont dans suivi.log, a cote des donnees."""
    log = DB_PATH.with_name("suivi.log")
    try:
        if log.exists() and log.stat().st_size > 1_000_000:
            os.replace(log, log.with_name("suivi.log.1"))
        f = open(log, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        f = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stderr = f
    print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} lancement (processus {os.getpid()}) =====")


def main(argv):
    # pythonw (double-clic sur le .pyw, Lancer_suivi.bat) : pas de terminal pour afficher les messages
    sans_terminal = sys.stdout is None or Path(sys.executable).stem.lower() == "pythonw"
    if sans_terminal:
        ouvrir_journal()
    try:
        _main(argv)
    except SystemExit as e:
        if sans_terminal and e.code not in (None, 0, 3):
            prevenir(str(e.code) if isinstance(e.code, str) else "Le suivi s'est arrêté : voir suivi.log.")
        raise
    except Exception:
        if not sans_terminal:
            raise
        import traceback
        traceback.print_exc()
        prevenir("Le suivi s'est arrêté sur une erreur. Les détails sont dans suivi.log.")
        sys.exit(1)


def _main(argv):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    console, fenetre = "--console" in argv, "--sans-fenetre" not in argv
    argv = [a for a in argv if a not in ("--console", "--sans-fenetre")]
    store = Store()
    cmd, args = (argv[0], argv[1:]) if argv else ("suivre", [])
    if store.erreur and (cmd != "suivre" or console):
        sys.exit(store.erreur)
    try:
        commande(store, cmd, args, console, fenetre)
    except Illisible as e:
        sys.exit(str(e))
    except (ValueError, LookupError) as e:
        sys.exit(e.args[0] if e.args else str(e))


def commande(store, cmd, args, console, fenetre):
    if cmd == "suivre":
        run(store, console, fenetre)
    elif cmd == "bilan":
        what = args[0] if args else "jour"
        # le MMR actuel n'a pas de sens a cote d'une journee passee
        print(report(store, *period(store, what), actuel=what in ("jour", "semaine", "tout")))
    elif cmd == "mmr" and not args:
        modes = sorted({e["mode"] for e in store.data["mmr"]})
        for m in modes:
            g, mesure = store.gain(m)
            print(f"{store.mode(m)[0]:<20}{store.mmr(m):>7}   {g:.1f} par match ({'mesuré' if mesure else 'par défaut'})")
        if not modes:
            print("Aucun MMR saisi. Exemple : python rl_tracker.py mmr 2v2 1114")
    elif cmd == "mmr" and len(args) == 2 and args[1].isdigit():
        mode = store.find_mode(args[0])
        if mode is None:
            sys.exit(f"Mode classé « {args[0]} » introuvable. Exemples : 1v1, 2v2, 3v3, hoops, rumble. "
                     "Pour un mode inconnu, utilise d'abord « nommer ... --classe ».")
        avant = store.saisir_mmr(mode, int(args[1]))
        g, mesure = store.gain(mode)
        print(f"{store.mode(mode)[0]} : MMR {args[1]} enregistré" + (f" (l'outil estimait {avant})" if avant else ""))
        if mesure:
            print(f"Gain/perte moyen mesuré : {g:.1f} par match.")
    elif cmd == "corriger" and args and args[0].upper() in ("V", "D", "IGNORER"):
        m = store.corriger(args[0])
        print(f"Dernier match ({m['date']}, {store.mode(m['mode'])[0]}) -> {args[0]}")
    elif cmd == "nommer" and len(args) >= 2 and args[0].isdigit():
        store.nommer(int(args[0]), args[1], "--classe" in args)
        print("Mode enregistré.")
    elif cmd == "moi" and args:
        n = store.definir_joueur(args[0])
        print(f"Joueur enregistré, {n} match(s) complété(s).")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
