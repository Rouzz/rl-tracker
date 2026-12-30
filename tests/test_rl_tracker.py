"""Tests du suivi, sans le jeu : un faux serveur TCP rejoue des matchs.

    python -m unittest discover -s tests -v

Tout se passe dans un dossier temporaire (RL_DB) : les vraies donnees ne sont jamais touchees.
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

ICI = Path(__file__).resolve().parent.parent
_tmp = tempfile.mkdtemp(prefix="rl_tests_")
os.environ["RL_DB"] = str(Path(_tmp) / "matchs.json")
os.environ["RL_PORT"] = "1"  # remplace par le port du faux serveur dans chaque test
sys.path.insert(0, str(ICI))
import rl_tracker as rl  # noqa: E402

MOI = ("Moi", "Steam|76561190000000001|0")
LUI = ("Adversaire", "Epic|abcdef0123|0")
COEQ = ("Coéquipier", "Steam|76561190000000002|0")


# ---------- messages de la Stats API ----------
def msg(event, data, en_chaine=True):
    """La Stats API envoie Data tantot en chaine JSON, tantot en objet : on teste les deux."""
    return json.dumps({"Event": event, "Data": json.dumps(data) if en_chaine else data}).encode()


def etat_jeu(guid, mode, score, equipes=((MOI, 0), (LUI, 1)), vainqueur=None, temps=300):
    teams = [{"TeamNum": 0, "Name": "Blue", "Score": score[0]}, {"TeamNum": 1, "Name": "Orange", "Score": score[1]}]
    game = {"Teams": teams, "TimeSeconds": temps, "bOvertime": False, "PlaylistId": mode,
            "bHasWinner": vainqueur is not None, "Winner": ["Blue", "Orange"][vainqueur] if vainqueur is not None else ""}
    players = [{"Name": n, "PrimaryId": pid, "TeamNum": t, "Goals": 0, "Assists": 0, "Saves": 0,
                "Score": 120, "Shots": 3, "Demos": 1}
               for (n, pid), t in equipes]
    return msg("UpdateState", {"MatchGuid": guid, "Game": game, "Players": players}, en_chaine=len(guid) % 2 == 0)


def debut(guid, mode, equipes=((MOI, 0), (LUI, 1))):
    return [etat_jeu(guid, mode, (0, 0), equipes),
            msg("RoundStarted", {"MatchGuid": guid}),
            msg("ClockUpdatedSeconds", {"MatchGuid": guid, "TimeSeconds": 299}, en_chaine=False)]


def match_complet(guid, mode, score, gagnant, equipes=((MOI, 0), (LUI, 1))):
    return debut(guid, mode, equipes) + [
        etat_jeu(guid, mode, score, equipes, temps=0),
        msg("MatchEnded", {"MatchGuid": guid, "WinnerTeamNum": gagnant}),
        msg("MatchDestroyed", {"MatchGuid": guid})]


def match_quitte(guid, mode, score=(0, 1)):
    return debut(guid, mode) + [etat_jeu(guid, mode, score, temps=120), msg("MatchDestroyed", {"MatchGuid": guid})]


# ---------- faux jeu ----------
class FauxJeu:
    """Ecoute comme le jeu sur 127.0.0.1 ; chaque connexion rejoue la liste suivante de messages."""
    def __init__(self, connexions, port=0, garder_ouvert=False):
        self.connexions, self.garder_ouvert = list(connexions), garder_ouvert
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen()
        self.port = self.srv.getsockname()[1]
        self.fini = threading.Event()
        threading.Thread(target=self._servir, daemon=True).start()

    def _servir(self):
        while self.connexions:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            flux = b"".join(self.connexions.pop(0))
            with c:
                # morceaux de taille bizarre : un JSON coupe en deux doit etre recolle
                for i in range(0, len(flux), 37):
                    c.sendall(flux[i:i + 37])
                    time.sleep(0.001)
                if self.garder_ouvert and not self.connexions:
                    self.fini.set()
                    time.sleep(30)
        self.fini.set()

    def fermer(self):
        self.srv.close()


class Silence:
    def __init__(self):
        self.lignes = []

    def log(self, txt=""):
        self.lignes.append(txt)

    def status(self, txt):
        pass


def attendre(cond, delai=8.0):
    fin = time.monotonic() + delai
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.05)
    return False


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=_tmp))
        self.db = self.dir / "matchs.json"
        rl.DB_PATH = self.db
        self.store = rl.Store(self.db)
        self.store.data["joueur"] = "Moi"
        self.store.save()
        self.jeu_ouvert = True
        self.suivi = None

    def tearDown(self):
        if self.suivi:
            self.suivi.stop.set()
            self.fil.join(5)

    def lancer(self, jeu):
        rl.PORT = jeu.port
        self.addCleanup(jeu.fermer)
        self.suivi = rl.Suivi(self.store, ui=Silence(), jeu_ouvert=lambda: self.jeu_ouvert, pause=0.1)
        self.fil = threading.Thread(target=self.suivi.boucle, daemon=True)
        self.fil.start()

    def matchs(self):
        return json.loads(self.db.read_text(encoding="utf-8"))["matchs"]


# ---------- scenarios de matchs ----------
class Scenarios(Base):
    def test_victoire(self):
        self.lancer(FauxJeu([match_complet("AAAA", 11, (3, 1), 0)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 1))
        m = self.matchs()[0]
        self.assertEqual((m["resultat"], m["mode"], m["score"]), ("V", 11, [3, 1]))

    def test_defaite_cote_orange(self):
        eq = ((LUI, 0), (MOI, 1))
        self.lancer(FauxJeu([match_complet("BBB", 13, (2, 0), 0, eq)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 1))
        self.assertEqual(self.matchs()[0]["resultat"], "D")
        e = self.suivi.etat()
        self.assertEqual((e["matchs"][0]["moi"], e["matchs"][0]["eux"]), (0, 2))  # vu par moi

    def test_match_quitte(self):
        self.lancer(FauxJeu([match_quitte("CCCC", 11), match_quitte("CCC2", 2)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 2))
        self.assertEqual([m["resultat"] for m in self.matchs()], ["Q", "Q"])
        lignes = {r["nom"]: r for r in rl.bilan(self.store, self.matchs())}
        self.assertEqual(lignes["2v2 classé"]["d"], 1)   # classé : compté en défaite
        self.assertEqual(lignes["2v2 casual"]["d"], 0)   # casual : ignoré
        self.assertEqual(lignes["2v2 casual"]["q"], 1)

    def test_quitte_puis_rejoint(self):
        rejoint = [etat_jeu("DDDD", 11, (1, 1)), msg("RoundStarted", {"MatchGuid": "DDDD"}),
                   etat_jeu("DDDD", 11, (2, 1)), msg("MatchEnded", {"MatchGuid": "DDDD", "WinnerTeamNum": 0}),
                   msg("MatchDestroyed", {"MatchGuid": "DDDD"})]
        self.lancer(FauxJeu([match_quitte("DDDD", 11, (1, 1)), rejoint]))
        self.assertTrue(attendre(lambda: self.matchs() and self.matchs()[-1]["resultat"] == "V"))
        self.assertEqual(len(self.matchs()), 1)  # complété, pas dupliqué
        self.assertEqual(self.matchs()[0]["score"], [2, 1])

    def test_coupure_entre_deux_matchs(self):
        self.lancer(FauxJeu([match_complet("EEEE", 11, (1, 0), 0), match_complet("FFFF", 11, (0, 1), 1)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 2))
        self.assertEqual([m["resultat"] for m in self.matchs()], ["V", "D"])
        self.assertFalse(self.suivi.session_finie)
        t = self.suivi.etat()["tableaux"]["session"]
        self.assertEqual((t[0]["v"], t[0]["d"]), (1, 1))

    def test_mode_inconnu_puis_nomme(self):
        self.lancer(FauxJeu([match_complet("GGGG", 61, (4, 2), 0)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 1))
        e = self.suivi.etat()
        self.assertEqual(e["inconnus"], [{"id": 61, "n": 1}])
        self.assertEqual(e["matchs"][0]["nom"], "Mode inconnu #61")
        self.suivi.action("nommer", {"id": 61, "nom": "4v4 classé", "classe": True})
        e = self.suivi.etat()
        self.assertEqual(e["inconnus"], [])
        self.assertEqual(e["matchs"][0]["nom"], "4v4 classé")
        self.assertIn(61, [m["id"] for m in e["modes_classes"]])

    def test_joueur_non_reconnu_puis_choisi(self):
        self.store.data["joueur"] = None
        self.store.save()
        eq = ((("Inconnu", "Epic|zz|0"), 0), (LUI, 1))
        self.lancer(FauxJeu([match_complet("HHHH", 11, (1, 0), 0, eq)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 1))
        self.assertEqual(self.matchs()[0]["resultat"], "?")
        e = self.suivi.etat()
        self.assertEqual(e["non_reconnus"], 1)
        self.assertEqual({c["nom"] for c in e["candidats"]}, {"Inconnu", "Adversaire"})
        self.assertEqual(self.suivi.action("moi", {"pseudo": "Inconnu"}), "Joueur enregistré, 1 match(s) complété(s)")
        self.assertEqual(self.matchs()[0]["resultat"], "V")

    def test_session_gardee_a_la_fermeture_puis_nouvelle(self):
        jeu = FauxJeu([match_complet("IIII", 11, (1, 0), 0)])
        self.lancer(jeu)
        self.assertTrue(attendre(lambda: len(self.matchs()) == 1))
        self.assertTrue(attendre(lambda: jeu.fini.is_set()))
        port = jeu.port
        jeu.fermer()
        self.jeu_ouvert = False
        self.assertTrue(attendre(lambda: self.suivi.session_finie))
        e = self.suivi.etat()
        self.assertEqual(e["tableaux"]["session"][0]["v"], 1)  # pas de retour à 0-0
        self.assertTrue(e["session_finie"])
        time.sleep(1.1)  # dates a la seconde : la nouvelle session doit commencer apres
        self.jeu_ouvert = True
        jeu2 = FauxJeu([match_complet("JJJJ", 11, (0, 2), 1)], port=port)
        self.addCleanup(jeu2.fermer)
        self.assertTrue(attendre(lambda: len(self.matchs()) == 2))
        e = self.suivi.etat()
        self.assertFalse(e["session_finie"])
        t = e["tableaux"]["session"]
        self.assertEqual((t[0]["v"], t[0]["d"]), (0, 1))

    def test_score_du_match_en_cours(self):
        jeu = FauxJeu([debut("KKKK", 11) + [etat_jeu("KKKK", 11, (2, 1), temps=95)]], garder_ouvert=True)
        self.lancer(jeu)
        self.assertTrue(attendre(lambda: jeu.fini.is_set() and self.suivi.etat()["en_cours"]))
        c = self.suivi.etat()["en_cours"]
        self.assertEqual((c["nom"], c["moi"], c["eux"], c["temps"], c["reconnu"]), ("2v2 classé", 2, 1, 95, True))
        self.assertTrue(self.suivi.etat()["connecte"])


# ---------- stockage et regles ----------
class Regles(Base):
    def test_frames_concatenees_et_data_objet(self):
        f = rl.Frames()
        flux = msg("A", {"MatchGuid": "x"}) + msg("B", {"MatchGuid": "y"}, en_chaine=False) + b'{"Event":"C","Da'
        self.assertEqual([e for e, _ in f.feed(flux)], ["A", "B"])
        self.assertEqual([e for e, _ in f.feed(b'ta":{"k":1}}')], ["C"])

    def test_journee_de_5h_a_5h(self):
        self.assertEqual(str(rl.jour(datetime(2026, 12, 30, 4, 59))), "2026-12-29")
        self.assertEqual(str(rl.jour(datetime(2026, 12, 30, 5, 0))), "2026-12-30")

    def test_mmr_estime_et_mesure(self):
        s = self.store
        s.data["mmr"] = [{"date": "2026-12-01T10:00:00", "mode": 11, "valeur": 1000}]
        s.data["matchs"] = [{"guid": f"g{i}", "date": f"2026-12-01T11:0{i}:00", "mode": 11, "resultat": "V",
                             "vainqueur": 0, "score": [1, 0], "joueurs": []} for i in range(2)]
        s.save()
        self.assertEqual(s.gain(11), (9.5, False))
        self.assertEqual(s.mmr(11), "~1019")
        pts = s.courbe(11)
        self.assertEqual([p["saisi"] for p in pts], [True, False, False])
        self.assertEqual(pts[-1]["v"], 1019)
        s.data["mmr"].append({"date": "2026-12-01T12:00:00", "mode": 11, "valeur": 1024})
        for i in range(2, 4):
            s.data["matchs"].append({"guid": f"g{i}", "date": f"2026-12-01T13:0{i}:00", "mode": 11,
                                     "resultat": "V", "vainqueur": 0, "score": [1, 0], "joueurs": []})
        s.data["mmr"].append({"date": "2026-12-01T14:00:00", "mode": 11, "valeur": 1046})
        self.assertEqual(s.gain(11), (46 / 4, True))

    def _rumble(self):
        """Placements en Rumble : aucun MMR avant, saisie apres chaque match."""
        s = self.store
        s.data["matchs"] = [
            {"guid": "R1", "date": "2026-12-30T20:00:00", "mode": 28, "resultat": "V", "vainqueur": 0, "score": [2, 1], "joueurs": []},
            {"guid": "R2", "date": "2026-12-30T20:10:00", "mode": 28, "resultat": "D", "vainqueur": 1, "score": [0, 1], "joueurs": []}]
        s.data["mmr"] = [{"date": "2026-12-30T20:08:00", "mode": 28, "valeur": 480},
                         {"date": "2026-12-30T20:18:00", "mode": 28, "valeur": 454}]
        s.save()

    def test_saisie_apres_match_un_seul_point(self):
        self._rumble()
        pts = self.store.courbe(28)
        self.assertEqual([(p["v"], p["saisi"], p.get("g")) for p in pts], [(480, True, "R1"), (454, True, "R2")])

    def test_variation_sans_mmr_de_depart(self):
        self._rumble()
        # depart estime : 480 - 9,5 (une victoire avant la premiere valeur connue)
        self.assertEqual(self.store.variation(28, "2026-12-30T19:00:00"), (round(454 - 470.5), False))
        self.store.data["mmr"].insert(0, {"date": "2026-12-30T19:30:00", "mode": 28, "valeur": 500})
        self.assertEqual(self.store.variation(28, "2026-12-30T19:00:00"), (-46, True))
        self.assertEqual(self.store.variation(28, "2026-12-30T19:45:00"), (454 - 500, True))

    def test_mmr_apres_match(self):
        self._rumble()
        s = self.store
        s.mmr_apres_match(470, 0, "R1")  # modifie la saisie existante
        self.assertEqual([e["valeur"] for e in s.saisies(28)], [470, 454])
        s.mmr_apres_match(None, 1, "R2")  # retire
        self.assertEqual(len(s.saisies(28)), 1)
        s.mmr_apres_match(460, 1, "R2")  # recree, juste apres le match
        self.assertEqual(s.saisies(28)[-1], {"date": "2026-12-30T20:10:01", "mode": 28, "valeur": 460})
        s.data["matchs"].insert(1, {"guid": "R0", "date": "2026-12-30T19:00:00", "mode": 28, "resultat": "V",
                                    "vainqueur": 0, "score": [1, 0], "joueurs": []})
        s.save()
        s.mmr_apres_match(490, 1, "R0")  # match ancien : saisie inseree a sa place chronologique
        self.assertEqual([e["valeur"] for e in json.loads(self.db.read_text(encoding="utf-8"))["mmr"]], [490, 470, 460])
        self.assertEqual(s.mmr(28), "460")
        with self.assertRaises(ValueError):
            s.data["matchs"].append({"guid": "C", "date": "2026-12-30T21:00:00", "mode": 2, "resultat": "V",
                                     "vainqueur": 0, "score": [1, 0], "joueurs": []})
            s.save()
            s.mmr_apres_match(500, -1, "C")  # casual

    def test_stats_du_tableau_des_scores(self):
        self.lancer(FauxJeu([match_complet("STAT", 11, (3, 1), 0)]))
        self.assertTrue(attendre(lambda: len(self.matchs()) == 1))
        self.store.add({"guid": "VIEUX", "date": rl.maintenant(), "mode": 11, "resultat": "V", "vainqueur": 0,
                        "score": [1, 0], "joueurs": [{"nom": "Moi", "id": "1", "equipe": 0, "buts": 1}]})
        vieux, neuf = self.suivi.etat()["matchs"]
        p = neuf["joueurs"][0]
        self.assertEqual((p["score"], p["tirs"], p["demos"], neuf["score"]), (120, 3, 1, [3, 1]))
        self.assertEqual((vieux["joueurs"][0]["buts"], vieux["joueurs"][0]["tirs"]), (1, None))  # inconnu, pas 0

    def test_rangs_fournis(self):
        r = rl.Rangs(ICI / "rangs.json")
        r.recharger_si_modifie()
        self.assertIsNone(r.erreur)
        self.assertEqual(set(r.modes), {i for i, (_, classe) in rl.MODES.items() if classe})
        x = r.rang(11, 1255)
        self.assertEqual((x["nom"], x["div"], x["division"]["manque"], x["rang"]["nom"], x["rang"]["manque"]),
                         ("Champion II", 3, 27, "Champion III", 59))
        self.assertEqual((r.rang(11, 1282)["div"], r.rang(11, 1281)["div"]), (4, 3))  # le seuil est inclus
        self.assertEqual(r.rang(11, 1282)["division"]["nom"], "Champion III")
        haut = r.rang(11, 2000)
        self.assertEqual((haut["nom"], haut["div"], haut["division"]), ("Supersonic Legend", None, None))
        self.assertEqual(r.rang(11, 0)["nom"], "Bronze I")
        self.assertIsNone(r.rang(61, 1000))

    def test_rangs_modifies_ou_faux(self):
        f = self.dir / "rangs.json"
        conf = json.loads((ICI / "rangs.json").read_text(encoding="utf-8"))
        suivi = rl.Suivi(self.store, ui=Silence())
        suivi.rangs = rl.Rangs(f)
        self.store.saisir_mmr(11, 1255)
        e = suivi.etat()
        self.assertEqual((e["courbes"][0]["rang"], e["erreur_rangs"]), (None, None))  # sans fichier
        f.write_text(json.dumps(conf), encoding="utf-8")
        e = suivi.etat(e["h"])
        self.assertEqual(e["courbes"][0]["rang"]["nom"], "Champion II")  # relu sans relancer
        conf["modes"]["11"]["seuils"]["Champion II"] = [1195, 1100, 1248, 1282]
        f.write_text(json.dumps(conf, indent=1), encoding="utf-8")
        e = suivi.etat(e["h"])
        self.assertIsNone(e["courbes"][0]["rang"])
        self.assertIn("Champion II : 1100", e["erreur_rangs"])
        self.assertIn(13, suivi.rangs.modes)  # les autres modes restent
        f.write_text("{ pas du json", encoding="utf-8")
        self.assertIn("illisible", suivi.etat(e["h"])["erreur_rangs"])

    def test_corriger_verifie_le_match(self):
        self.store.add({"guid": "Z1", "date": rl.maintenant(), "mode": 11, "resultat": "V", "vainqueur": 0,
                        "score": [1, 0], "joueurs": []})
        self.assertEqual(self.store.corriger("ignorer")["resultat"], "X")
        with self.assertRaises(LookupError):
            self.store.corriger("V", 0, guid="AUTRE")
        with self.assertRaises(ValueError):
            self.store.corriger("Q")

    def test_fichier_illisible_jamais_ecrase(self):
        self.db.write_text("{ pas du json", encoding="utf-8")
        avant = self.db.read_bytes()
        suivi = rl.Suivi(self.store, ui=Silence())
        e = suivi.etat()
        self.assertIn("illisible", e["erreur"])
        with self.assertRaises(rl.Illisible):
            self.store.saisir_mmr(11, 1200)
        m = {"guid": "W1", "date": rl.maintenant(), "mode": 11, "resultat": "V", "vainqueur": 0,
             "score": [1, 0], "joueurs": []}
        self.assertFalse(self.store.add(m))
        self.assertEqual(self.db.read_bytes(), avant)
        # reparation : le match garde en memoire est enregistre
        time.sleep(0.05)
        self.db.write_text(json.dumps({"joueur": "Moi", "modes": {}, "mmr": [], "matchs": []}), encoding="utf-8")
        self.assertIsNone(suivi.etat()["erreur"])
        self.assertEqual([x["guid"] for x in self.matchs()], ["W1"])

    def test_format_du_fichier_inchange(self):
        self.store.add({"guid": "F1", "date": rl.maintenant(), "mode": 11, "resultat": "V", "vainqueur": 0,
                        "score": [1, 0], "joueurs": []})
        self.store.saisir_mmr(11, 1100)
        self.store.nommer(61, "X", False)
        d = json.loads(self.db.read_text(encoding="utf-8"))
        self.assertEqual(set(d), {"joueur", "modes", "mmr", "matchs"})
        self.assertEqual(set(d["mmr"][0]), {"date", "mode", "valeur"})
        self.assertEqual(d["modes"], {"61": {"nom": "X", "classe": False}})

    def test_verrou_ancien_et_nouveau_format(self):
        f = open(self.dir / "v.lock", "a+", encoding="ascii")
        f.write("49832")
        self.assertEqual(rl.lire_verrou(f), ("49832", None))
        rl.ecrire_verrou(f, 8770)
        self.assertEqual(rl.lire_verrou(f), (str(os.getpid()), 8770))
        f.close()

    def test_commandes_du_terminal(self):
        env = {**os.environ, "RL_DB": str(self.db)}
        self.store.add({"guid": "T1", "date": rl.maintenant(), "mode": 11, "resultat": "?", "vainqueur": 1,
                        "score": [0, 1], "joueurs": [{"nom": "Toto", "id": "1", "equipe": 1}]})
        run = lambda *a: subprocess.run([sys.executable, str(ICI / "rl_tracker.py"), *a], env=env,
                                        capture_output=True, text=True, encoding="utf-8")
        self.assertIn("1 match(s) complété(s)", run("moi", "Toto").stdout)
        self.assertEqual(self.matchs()[0]["resultat"], "V")
        run("corriger", "D")
        self.assertEqual(self.matchs()[0]["resultat"], "D")
        self.assertIn("enregistré", run("mmr", "2v2", "1200").stdout)
        self.db.write_text("{", encoding="utf-8")
        r = run("corriger", "V")
        self.assertEqual(r.returncode, 1)
        self.assertIn("illisible", r.stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), "{")


# ---------- interface web ----------
class Web(Base):
    def setUp(self):
        super().setUp()
        self.suivi = rl.Suivi(self.store, ui=Silence())
        self.fil = threading.Thread(target=lambda: None)
        self.fil.start()
        self.srv = rl.demarrer_interface(self.suivi, port=self._port_libre())
        self.port = self.srv.server_address[1]
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    @staticmethod
    def _port_libre():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def req(self, methode, chemin, corps=None, **entetes):
        cx = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}"}
        if corps is not None and not isinstance(corps, bytes):
            corps = json.dumps(corps).encode()
            h["Content-Type"] = "application/json"
        h.update({k.replace("_", "-"): v for k, v in entetes.items()})
        cx.request(methode, chemin, body=corps, headers=h)
        r = cx.getresponse()
        data = r.read()
        cx.close()
        try:
            return r.status, json.loads(data), r
        except ValueError:
            return r.status, data, r

    def test_page_et_etat(self):
        code, page, r = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"<!DOCTYPE html>", page)
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        code, e, _ = self.req("GET", "/api/etat")
        self.assertEqual(code, 200)
        self.assertEqual(e["matchs"], [])
        code, e2, _ = self.req("GET", "/api/etat?h=" + e["h"])
        self.assertEqual(e2, {"inchange": True, "h": e["h"]})

    def test_host_et_origin_verifies(self):
        self.assertEqual(self.req("GET", "/api/etat", Host="evil.com")[0], 403)
        self.assertEqual(self.req("GET", "/api/etat", Host=f"evil.com:{self.port}")[0], 403)
        self.assertEqual(self.req("POST", "/api/mmr", {"mode": 11, "valeur": 1}, Origin="http://evil.com")[0], 403)
        self.assertEqual(self.req("POST", "/api/mmr", {"mode": 11, "valeur": 1}, Origin="null")[0], 403)
        ok = self.req("POST", "/api/mmr", {"mode": 11, "valeur": 1100}, Origin=f"http://localhost:{self.port}")
        self.assertEqual(ok[0], 200)

    def test_post_exige_du_json(self):
        code, _, _ = self.req("POST", "/api/mmr", b"mode=11&valeur=1", Content_Type="text/plain")
        self.assertEqual(code, 415)
        code, _, _ = self.req("POST", "/api/mmr", b"pas du json", Content_Type="application/json")
        self.assertEqual(code, 400)
        self.assertEqual(self.req("POST", "/api/rien", {})[0], 404)
        self.assertEqual(self.req("POST", "/api/mmr", {"mode": 11})[0], 400)
        self.assertEqual(self.req("POST", "/api/mmr", {"mode": 1, "valeur": 1000})[0], 400)  # casual

    def test_mmr_match_par_interface(self):
        self.store.add({"guid": "M1", "date": "2026-12-30T20:00:00", "mode": 28, "resultat": "V", "vainqueur": 0,
                        "score": [1, 0], "joueurs": []})
        code, rep, _ = self.req("POST", "/api/mmr_match", {"index": 0, "guid": "M1", "valeur": 512})
        self.assertEqual(code, 200, rep)
        e = self.req("GET", "/api/etat")[1]
        self.assertEqual(e["matchs"][0]["mmr"], [512, True])
        self.assertEqual(self.req("POST", "/api/mmr_match", {"index": 0, "guid": "M1", "valeur": None})[0], 200)
        self.assertEqual(self.req("GET", "/api/etat")[1]["matchs"][0]["mmr"], [None, False])

    def test_images_des_rangs(self):
        self.suivi.rangs = rl.Rangs(self.dir / "rangs.json")
        self.assertEqual(self.req("GET", "/api/etat")[1]["images_rangs"], {})
        (self.dir / "rangs").mkdir()
        for nom in ("17.png", "23.png", "secret.txt"):
            (self.dir / "rangs" / nom).write_bytes(b"\x89PNG" + nom.encode())
        images = self.req("GET", "/api/etat")[1]["images_rangs"]
        self.assertEqual(list(images), ["16"])  # Champion II
        code, corps, r = self.req("GET", images["16"])
        self.assertEqual((code, corps, r.getheader("Content-Type")), (200, b"\x89PNG17.png", "image/png"))
        for chemin in ("/rangs/3", "/rangs/secret.txt", "/rangs/../rangs.json", "/rangs/..%2Frangs.json"):
            self.assertEqual(self.req("GET", chemin)[0], 404)

    def test_corriger_par_interface(self):
        self.store.add({"guid": "C1", "date": rl.maintenant(), "mode": 11, "resultat": "V", "vainqueur": 0,
                        "score": [1, 0], "joueurs": []})
        code, rep, _ = self.req("POST", "/api/corriger", {"index": 0, "guid": "C1", "resultat": "X"})
        self.assertEqual((code, rep["ok"]), (200, True))
        self.assertEqual(self.matchs()[0]["resultat"], "X")
        self.assertEqual(self.req("POST", "/api/corriger", {"index": 0, "guid": "AUTRE", "resultat": "V"})[0], 409)

    def test_illisible_cote_web(self):
        self.db.write_text("[1,", encoding="utf-8")
        code, e, _ = self.req("GET", "/api/etat")
        self.assertEqual(code, 200)
        self.assertIn("illisible", e["erreur"])
        code, rep, _ = self.req("POST", "/api/mmr", {"mode": 11, "valeur": 1100})
        self.assertEqual(code, 409)
        self.assertEqual(self.db.read_text(encoding="utf-8"), "[1,")

    def test_ping_et_relance(self):
        self.assertTrue(rl.interface_vivante(self.port, os.getpid()))
        self.assertFalse(rl.interface_vivante(self.port, 1))
        self.assertFalse(rl.interface_vivante(self._port_libre(), os.getpid()))

    def test_fermer_la_fenetre_arrete_le_suivi(self):
        self.suivi.arret_auto, self.suivi.delai_fermeture = True, 0.3
        self.req("GET", "/api/etat")
        self.assertEqual(self.req("POST", "/api/fermer", {})[0], 200)
        self.suivi.verifier_fenetre()
        self.assertFalse(self.suivi.stop.is_set())  # delai pour un rechargement
        time.sleep(0.4)
        self.suivi.verifier_fenetre()
        self.assertTrue(self.suivi.stop.is_set())

    def test_rechargement_ne_ferme_pas(self):
        self.suivi.arret_auto, self.suivi.delai_fermeture = True, 1.5
        self.req("POST", "/api/fermer", {})
        time.sleep(1.1)
        self.req("GET", "/api/etat")  # la page rechargee revient
        time.sleep(0.6)
        self.suivi.verifier_fenetre()
        self.assertFalse(self.suivi.stop.is_set())

    def test_fenetre_jamais_ouverte_ou_muette(self):
        self.suivi.arret_auto, self.suivi.delai_ouverture = True, 0.1
        time.sleep(0.2)
        self.suivi.verifier_fenetre()
        self.assertTrue(self.suivi.stop.is_set())
        s2 = rl.Suivi(self.store, ui=Silence())
        s2.arret_auto, s2.delai_silence = True, 0.1
        s2.page_vue()
        time.sleep(0.2)
        s2.verifier_fenetre()
        self.assertTrue(s2.stop.is_set())

    def test_sans_fenetre_pas_d_arret(self):
        self.suivi.delai_ouverture = 0
        self.suivi.verifier_fenetre()
        self.assertFalse(self.suivi.stop.is_set())

    def test_activer_stats_api(self):
        cfg = self.dir / "Config"
        cfg.mkdir()
        (cfg / "DefaultStatsAPI.ini").write_text("[TAGame.MatchStatsExporter_TA]\nPacketSendRate=0\n", encoding="utf-8")
        self.suivi.config = rl.etat_stats_api(cfg)
        self.assertEqual(self.req("GET", "/api/etat")[1]["config"], str(cfg / "DefaultStatsAPI.ini"))
        code, rep, _ = self.req("POST", "/api/activer_api", {})
        self.assertEqual(code, 200, rep)
        self.assertIsNone(rl.etat_stats_api(cfg))
        self.assertTrue((cfg / "DefaultStatsAPI.ini.bak").exists())
        self.assertIsNone(self.req("GET", "/api/etat")[1]["config"])

    def test_port_occupe_repli(self):
        occupe = socket.socket()
        occupe.bind(("127.0.0.1", 0))
        occupe.listen()
        self.addCleanup(occupe.close)
        p = occupe.getsockname()[1]
        srv = rl.demarrer_interface(self.suivi, port=p)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.assertNotEqual(srv.server_address[1], p)
        self.assertEqual(srv.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
