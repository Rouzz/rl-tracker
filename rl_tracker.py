#!/usr/bin/env python3
"""Suivi victoires/defaites Rocket League, base sur la Stats API officielle.

  python rl_tracker.py                    lance le suivi (a laisser tourner)
  python rl_tracker.py bilan [jour|hier|semaine|tout|AAAA-MM-JJ]
  python rl_tracker.py mmr 2v2 1114       note le MMR affiche par le jeu (sans argument : liste)
  python rl_tracker.py corriger V|D|ignorer   corrige le dernier match
  python rl_tracker.py nommer 61 "4v4 classe" --classe
  python rl_tracker.py moi "MonPseudo"    si le joueur n'est pas reconnu

Donnees : matchs.json, a cote de ce script. Python 3.9+, aucune dependance.
"""
import codecs
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

try:
    import msvcrt
    import winreg
except ImportError:
    msvcrt = winreg = None

DB_PATH = Path(os.environ.get("RL_DB") or Path(__file__).resolve().parent / "matchs.json")
HOST, PORT = "127.0.0.1", int(os.environ.get("RL_PORT", 49123))
MMR_PAR_MATCH = 9.5   # par defaut, tant que les MMR saisis ne permettent pas de le mesurer
HEURE_BASCULE = 5     # un match joue a 1h du matin compte pour la veille
STEAM64_BASE = 76561197960265728

# id -> (nom, classe). IDs connus de la communaute, non documentes par Psyonix.
MODES = {
    1: ("1v1 casual", False), 2: ("2v2 casual", False), 3: ("3v3 casual", False),
    4: ("4v4 casual", False), 6: ("Match privé", False),
    10: ("1v1 classé", True), 11: ("2v2 classé", True), 13: ("3v3 classé", True),
    27: ("Hoops classé", True), 28: ("Rumble classé", True),
    29: ("Dropshot classé", True), 30: ("Snow Day classé", True),
    34: ("Tournoi", False),
}


# ---------- stockage ----------
class Store:
    def __init__(self, path=DB_PATH):
        self.path = Path(path)
        self.data = {"joueur": None, "modes": {}, "mmr": [], "matchs": []}
        self.load()

    def load(self):
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8-sig")))
            except ValueError as e:
                sys.exit(f"{self.path.name} est illisible ({e}).\n"
                         f"Corrige-le, ou remplace-le par {self.path.name}.bak. Rien n'a été modifié.")

    def save(self):
        """Ecriture atomique : un plantage ne peut pas laisser un fichier a moitie ecrit."""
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
                return
            except PermissionError:  # Windows : fichier ouvert ailleurs un instant
                if essai == 9:
                    raise
                time.sleep(0.3)

    def mode(self, pid):
        m = self.data["modes"].get(str(pid))
        if m:
            return m["nom"], m["classe"]
        return MODES.get(pid, (f"Mode inconnu #{pid}", False))

    def net(self, mode, apres, avant="9999"):
        """Victoires moins defaites (match quitte = defaite) entre deux dates."""
        return sum(1 if m["resultat"] == "V" else -1 for m in self.data["matchs"]
                   if m["mode"] == mode and m["resultat"] in ("V", "D", "Q") and apres < m["date"] <= avant)

    def gain(self, mode):
        """(MMR moyen par match, mesure ?) d'apres les MMR saisis."""
        pts, total, poids = [e for e in self.data["mmr"] if e["mode"] == mode], 0, 0
        for a, b in zip(pts, pts[1:]):
            n, delta = self.net(mode, a["date"], b["date"]), b["valeur"] - a["valeur"]
            # hors de cette plage : matchs non suivis ou reset de saison, on ignore
            if n and 5 <= delta / n <= 15:
                total, poids = total + abs(delta), poids + abs(n)
        return (total / poids, True) if poids >= 3 else (MMR_PAR_MATCH, False)

    def mmr(self, mode):
        """MMR actuel en texte : exact juste apres une saisie, sinon estime (~)."""
        pts = [e for e in self.data["mmr"] if e["mode"] == mode]
        if not pts:
            return ""
        last = pts[-1]
        joue = any(m["mode"] == mode and m["date"] > last["date"] and m["resultat"] in ("V", "D", "Q")
                   for m in self.data["matchs"])
        val = last["valeur"] + self.net(mode, last["date"]) * self.gain(mode)[0]
        return f"{'~' if joue else ''}{val:.0f}"

    def find_mode(self, txt):
        """'2v2', '2v2 classe', 'hoops' ou un identifiant -> id d'un mode classe."""
        ids = set(MODES) | {int(k) for k in self.data["modes"]}
        ok = [i for i in ids if self.mode(i)[1]
              and (txt == str(i) or self.mode(i)[0].lower().startswith(txt.lower()))]
        return ok[0] if len(ok) == 1 else None

    def add(self, match):
        """Ajoute un match. Un match quitte puis rejoint est complete, pas duplique."""
        self.load()  # reprend une correction faite entre-temps depuis une autre fenetre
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
        self.save()


# ---------- Steam / configuration du jeu ----------
def reg(path, name):
    if not winreg:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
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


def check_config():
    folder = find_game()
    if not folder:
        print("Installation Steam de Rocket League introuvable : configuration à faire à la main.")
        return
    ini = folder / "TAStatsAPI.ini"
    if not ini.exists():
        ini = folder / "DefaultStatsAPI.ini"
    raw = ini.read_bytes() if ini.exists() else b""
    enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig" if raw[:3] == b"\xef\xbb\xbf" else "latin-1"
    old = raw.decode(enc)
    new = patch_ini(old)
    if new == old:
        return
    print(f"La Stats API n'est pas activée dans :\n  {ini}")
    if input("L'activer maintenant ? (une copie .bak est faite) [o/n] ").strip().lower() not in ("o", "oui", "y"):
        return
    try:
        if ini.exists() and not Path(str(ini) + ".bak").exists():
            shutil.copy2(ini, str(ini) + ".bak")
        ini.write_bytes(new.encode(enc))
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
            if i in (p["id"].lower(), p["nom"].lower()):
                return p
    return None


class Tracker:
    def __init__(self, store, ident, log=print):
        self.store, self.ident, self.log = store, ident, log
        self.cur = None

    def handle(self, ev, d):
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
                            "score": [0, 0], "joueurs": {}, "vainqueur": None}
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
                "buts": p.get("Goals", 0), "passes": p.get("Assists", 0), "arrets": p.get("Saves", 0)}

    def quit(self):
        c = self.cur
        if c and not c["ended"]:
            if c["vainqueur"] is not None:
                self.finish(c["vainqueur"])
            elif c["started"]:
                self.finish(None)
        self.cur = None

    def finish(self, winner):
        c = self.cur
        c["ended"] = True
        players = list(c["joueurs"].values())
        me = find_me(players, self.ident)
        res = "Q" if winner is None else "?" if me is None else "V" if me["equipe"] == winner else "D"
        self.store.add({"guid": c["guid"], "date": datetime.now().isoformat(timespec="seconds"),
                        "mode": c["mode"], "resultat": res, "vainqueur": winner,
                        "score": c["score"], "joueurs": players})
        label = {"V": "VICTOIRE", "D": "DÉFAITE", "Q": "QUITTÉ", "?": "JOUEUR NON RECONNU"}[res]
        a, b = c["score"] if not me or me["equipe"] == 0 else c["score"][::-1]
        self.log(f"{datetime.now():%H:%M}  {self.store.mode(c['mode'])[0]:<18} {label}  {a}-{b}"
                 + (f"   MMR {self.store.mmr(c['mode'])}" if self.store.mmr(c["mode"]) else ""))
        if res == "?":
            self.log("  Joueurs : " + ", ".join(p["nom"] for p in players))
            self.log('  Lance : python rl_tracker.py moi "TonPseudo" (les matchs passés seront complétés)')


# ---------- bilans ----------
def jour(dt):
    return (dt - timedelta(hours=HEURE_BASCULE)).date()


def compte(classe, res):
    """(V, D, quittes). Quitter un match classe compte comme une defaite ; en casual on l'ignore."""
    q = res.count("Q")
    return res.count("V"), res.count("D") + (q if classe else 0), q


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

    def clear(self):
        if self.shown:
            print("\r" + " " * len(self.shown) + "\r", end="", flush=True)
            self.shown = ""

    def log(self, txt=""):
        self.clear()
        print(txt, flush=True)

    def status(self, txt):
        txt = txt[:max(10, shutil.get_terminal_size().columns - 1)]  # sur 2 lignes, \r ne marcherait plus
        if self.live and txt != self.shown:
            self.clear()
            print(txt, end="", flush=True)
            self.shown = txt


def report(store, matches, title, actuel=True):
    out = ["", f"=== {title} ==="]
    rows = {}
    for m in matches:
        if m["resultat"] in ("V", "D", "Q"):
            rows.setdefault(m["mode"], []).append(m["resultat"])
    if not rows:
        out.append("Aucun match.")
    else:
        out.append(f"{'Mode':<20}{'V':>4}{'D':>4}{'Ratio':>8}{'+/-':>7}{'MMR':>7}".rstrip())
        tv = td = 0
        for mode, r in sorted(rows.items(), key=lambda x: -len(x[1])):
            nom, classe = store.mode(mode)
            v, d, q = compte(classe, r)
            tv, td = tv + v, td + d
            pct = f"{100 * v / (v + d):.0f} %" if v + d else "-"
            mmr = f"{(v - d) * store.gain(mode)[0]:+.0f}" if classe else ""
            now = store.mmr(mode) if classe and actuel else ""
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


def touche_f(secondes):
    """True si F est presse avant la fin du delai."""
    fin = time.monotonic() + secondes
    while msvcrt and time.monotonic() < fin:
        if msvcrt.kbhit() and msvcrt.getwch().lower() == "f":
            return True
        time.sleep(0.1)
    return False


def instance_unique():
    f = open(DB_PATH.with_suffix(".lock"), "a+", encoding="ascii")
    if not verrouiller(f):
        f.seek(0)
        pid = f.read().strip()
        print(f"Le suivi tourne déjà (processus {pid or 'inconnu'}).")
        print("Appuie sur F dans les 10 secondes pour l'arrêter et le remplacer par celui-ci.")
        if not (pid.isdigit() and touche_f(10)):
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
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


# ---------- boucle principale ----------
def run(store):
    verrou = instance_unique()  # garder la reference : le verrou vit avec le fichier ouvert
    check_config()
    sid, name = steam_identity()
    print(f"Joueur : {store.data['joueur'] or name or sid or 'non détecté'}")
    if store.data["matchs"]:
        for what in ("jour", "semaine"):
            print(report(store, *period(store, what)))
        print()
    print("En attente de Rocket League... (Ctrl+C pour le bilan et quitter)")
    ui = Console()
    tracker = Tracker(store, [store.data["joueur"], sid, name], ui.log)
    session, seen = datetime.now().isoformat(timespec="seconds"), False

    vu = [0.0, None]  # dernier controle, date de modification du fichier

    def refresh():
        """Met a jour la ligne de session, y compris apres une correction dans une autre fenetre."""
        if time.monotonic() - vu[0] < 0.5:
            return
        vu[0] = time.monotonic()
        try:
            mtime = store.path.stat().st_mtime_ns if store.path.exists() else 0
            if mtime != vu[1]:
                store.load()
                vu[1] = mtime
        except (OSError, SystemExit):
            return  # fichier en cours d'edition : on reessaiera
        ui.status(ligne_session(store, [m for m in store.data["matchs"] if m["date"] >= session]))

    def summary():
        store.load()
        ms = [m for m in store.data["matchs"] if m["date"] >= session]
        if ms:
            ui.log(report(store, ms, "Session"))
            day, title = period(store, "jour")
            if len(day) > len(ms):
                ui.log(report(store, day, title))
            ui.log()

    try:
        while True:
            try:
                sock = socket.create_connection((HOST, PORT), timeout=1)
            except OSError:
                # le socket peut se fermer entre deux matchs : seule la fermeture du jeu clot la session
                if seen and not game_running():
                    tracker.quit()
                    summary()
                    session, seen = datetime.now().isoformat(timespec="seconds"), False
                    ui.log("Jeu fermé. En attente de la prochaine session...")
                if seen:
                    refresh()
                time.sleep(2)
                continue
            if not seen:
                ui.log("Connecté à Rocket League.")
            seen, frames = True, Frames()
            with sock:
                while True:
                    refresh()
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    for ev, data in frames.feed(chunk):
                        tracker.handle(ev, data)
            time.sleep(1)
    except KeyboardInterrupt:
        summary()


def main(argv):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    store = Store()
    cmd, args = (argv[0], argv[1:]) if argv else ("suivre", [])
    if cmd == "suivre":
        run(store)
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
        avant = store.mmr(mode)
        store.data["mmr"].append({"date": datetime.now().isoformat(timespec="seconds"),
                                  "mode": mode, "valeur": int(args[1])})
        store.save()
        g, mesure = store.gain(mode)
        print(f"{store.mode(mode)[0]} : MMR {args[1]} enregistré" + (f" (l'outil estimait {avant})" if avant else ""))
        if mesure:
            print(f"Gain/perte moyen mesuré : {g:.1f} par match.")
    elif cmd == "corriger" and args and args[0].upper() in ("V", "D", "IGNORER"):
        if not store.data["matchs"]:
            sys.exit("Aucun match.")
        m = store.data["matchs"][-1]
        m["resultat"] = args[0].upper() if len(args[0]) == 1 else "X"
        store.save()
        print(f"Dernier match ({m['date']}, {store.mode(m['mode'])[0]}) -> {args[0]}")
    elif cmd == "nommer" and len(args) >= 2 and args[0].isdigit():
        store.data["modes"][args[0]] = {"nom": args[1], "classe": "--classe" in args}
        store.save()
        print("Mode enregistré.")
    elif cmd == "moi" and args:
        store.data["joueur"] = args[0]
        n = 0
        for m in store.data["matchs"]:
            me = find_me(m["joueurs"], [args[0]]) if m["resultat"] == "?" else None
            if me:
                m["resultat"], n = ("V" if me["equipe"] == m["vainqueur"] else "D"), n + 1
        store.save()
        print(f"Joueur enregistré, {n} match(s) complété(s). Relance le suivi s'il tourne.")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
