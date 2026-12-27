import datetime as dt
import os
import tempfile
import unittest

import tracker


class TestTracker(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        os.environ["PATRIMOINE_DONNEES"] = self.dossier.name

    def tearDown(self):
        del os.environ["PATRIMOINE_DONNEES"]
        self.dossier.cleanup()

    def operation(self, **champs):
        base = dict(classe="Bourse", type="Achat", enveloppe="PEA", etablissement="Courtier",
                    support="ETF", date="2027-01-05", montant="100", parts="2", frais="")
        tracker.ajouter_operation({**base, **champs})

    def position(self):
        return tracker.etat()["positions"][0]

    def test_montants_francais(self):
        self.assertEqual(tracker.lire_montant("1 234,56 €"), 1234.56)
        self.assertEqual(tracker.lire_montant("1.234,56"), 1234.56)
        self.assertEqual(tracker.lire_montant("0,0165"), 0.0165)
        self.assertIsNone(tracker.lire_montant(" "))
        for faux in ("abc", "nan", "inf"):
            with self.assertRaises(ValueError):
                tracker.lire_montant(faux)

    def test_achat_vente_et_cours(self):
        self.operation(montant="101", frais="1")
        self.assertEqual(self.position()["valeur"], 100)
        tracker.mettre_a_jour_cours({"ETF": "60"}, "2027-02-01")
        self.operation(type="Vente", montant="60", parts="1")
        p = self.position()
        self.assertEqual((p["parts"], p["investi"], p["valeur"]), (1, 41, 60))
        self.assertEqual(p["date_prix"], "2027-02-01")

    def test_livret_avec_interets_et_retrait(self):
        commun = dict(classe="Épargne", enveloppe="LDDS", etablissement="Banque", support="", parts="")
        for genre, montant in (("Versement", "1000"), ("Intérêts", "20"), ("Retrait", "200")):
            self.operation(type=genre, montant=montant, **commun)
        p = self.position()
        self.assertEqual((p["valeur"], p["investi"]), (820, 800))

    def test_operations_refusees_sans_rien_ecrire(self):
        for faux in (dict(montant="-5"), dict(parts=""), dict(support=" "), dict(date="05/01/2027"),
                     dict(type="Retrait"), dict(enveloppe="")):
            with self.assertRaises(ValueError):
                self.operation(**faux)
        self.assertEqual(tracker.lire("operations"), [])
        self.assertEqual(tracker.lire("supports"), [])

    def test_suppression(self):
        self.operation()
        self.operation(montant="50", parts="1")
        tracker.supprimer_operation(1)
        self.assertEqual([o["montant"] for o in tracker.lire("operations")], [50])
        with self.assertRaises(ValueError):
            tracker.supprimer_operation(99)

    def test_avoirs(self):
        tracker.saisir_avoir(dict(nom="Compte courant", enveloppe="Compte courant", valeur="500"))
        tracker.saisir_avoir(dict(nom="Crowdfunding", valeur="100", investi="90"))
        tracker.saisir_avoir(dict(nom="Compte courant", valeur="700"))
        total = tracker.etat()["totaux"]["Autres"]
        self.assertEqual((total["valeur"], total["investi"]), (800, 790))
        tracker.photographier("2027-01-31")
        photo = next(h for h in tracker.lire("historique") if h["classe"] == "Autres")
        self.assertEqual(photo["valeur"], 100)

    def test_avoir_date_et_nature_conservees(self):
        tracker.saisir_avoir(dict(nom="Obligation", valeur="100", nature="Obligations", date_achat="2027-01-02"))
        tracker.saisir_avoir(dict(nom="Obligation", valeur="110"))
        a = tracker.lire("avoirs")[0]
        self.assertEqual((a["nature"], a["date_achat"], a["investi"]), ("Obligations", "2027-01-02", 100))

    def test_cours_automatiques(self):
        jour = dt.date(2027, 1, 10)
        for nom in ("USD", "Vieux", "Suspect", "Panne", "Fonds"):
            self.operation(support=nom, code="" if nom == "Fonds" else f"LON:{nom}")
        reponses = {
            "USD.L": (55, "USD", jour), "EURUSD=X": (1.1, "USD", jour),
            "Vieux.L": (50, "EUR", dt.date(2024, 1, 26)), "Suspect.L": (500, "EUR", jour),
        }

        def source(nom):
            if nom not in reponses:
                raise OSError("hors ligne")
            return reponses[nom]

        resultat = tracker.actualiser_cours(source, jour)["actualisation"]
        prix = {s["support"]: s["prix"] for s in tracker.lire("supports")}
        self.assertEqual(prix, {"USD": 50, "Vieux": 50, "Suspect": 50, "Panne": 50, "Fonds": 50})
        self.assertEqual(resultat["mis_a_jour"], 1)
        self.assertEqual(set(resultat["refus"]), {"Vieux", "Suspect", "Panne"})
        self.assertEqual(tracker.lire("supports")[0]["date_prix"], "2027-01-10")

    def test_une_photo_par_jour(self):
        self.operation()
        tracker.photographier("2027-01-31")
        tracker.photographier("2027-01-31")
        self.assertEqual(len(tracker.lire("historique")), len(tracker.CLASSES))


if __name__ == "__main__":
    unittest.main()
