#!/usr/bin/env python3
"""Suivi de patrimoine local, par support. Aucune connexion aux banques.

Seul appel extérieur : les cours des supports cotés, demandés à Yahoo Finance
avec le seul symbole boursier.
"""

import csv
import datetime as dt
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent
PORT = int(os.environ.get("PATRIMOINE_PORT", "8765"))

CLASSES = ["Épargne", "Bourse", "Autres"]
# Types d'opération par classe ; ceux de SORTIES sont enregistrés en négatif.
TYPES = {"Épargne": ["Versement", "Retrait", "Intérêts"], "Bourse": ["Achat", "Vente", "Parrainage"]}
SORTIES = {"Retrait", "Vente"}

TABLES = {
    "operations": ["id", "date", "classe", "enveloppe", "etablissement", "type", "support", "montant", "frais", "parts"],
    "supports": ["support", "code", "categorie", "prix", "date_prix", "cotation"],
    "avoirs": ["nom", "classe", "enveloppe", "investi", "frais", "valeur", "date_valeur", "nature", "date_achat"],
    "historique": ["date", "classe", "investi", "valeur"],
}
NOMBRES = {"id", "montant", "frais", "parts", "prix", "investi", "valeur"}
verrou = threading.Lock()

# Argent disponible : sa valeur est son prix d'achat, et il reste hors de l'historique.
LIQUIDITES = {"Compte courant", "Espèces"}

# Code boursier « PLACE:CODE » (façon Google Finance) vers suffixe Yahoo.
PLACES = {"EPA": ".PA", "BIT": ".MI", "LON": ".L", "AMS": ".AS", "ETR": ".DE"}
AGE_MAXIMAL = 10  # jours
ECART_MAXIMAL = 0.3


def dossier_donnees():
    chemin = Path(os.environ.get("PATRIMOINE_DONNEES", DOSSIER / "donnees"))
    chemin.mkdir(mode=0o700, parents=True, exist_ok=True)
    return chemin


def ecrire(chemin, texte):
    """Écriture atomique, avec copie de la version précédente en .bak."""
    if chemin.exists():
        sauvegarde = chemin.with_name(chemin.name + ".bak")
        sauvegarde.write_bytes(chemin.read_bytes())
        sauvegarde.chmod(0o600)
    provisoire = chemin.with_name(chemin.name + ".tmp")
    provisoire.write_text(texte, encoding="utf-8")
    provisoire.chmod(0o600)
    provisoire.replace(chemin)


def lire(table):
    chemin = dossier_donnees() / f"{table}.csv"
    if not chemin.exists():
        return []
    with chemin.open(encoding="utf-8", newline="") as f:
        lignes = list(csv.DictReader(f))
    for ligne in lignes:
        for champ in NOMBRES & ligne.keys():
            ligne[champ] = float(ligne[champ] or 0)
    return lignes


def sauver(table, lignes):
    tampon = io.StringIO()
    sortie = csv.DictWriter(tampon, fieldnames=TABLES[table], lineterminator="\n")
    sortie.writeheader()
    sortie.writerows(lignes)
    ecrire(dossier_donnees() / f"{table}.csv", tampon.getvalue())


def lire_montant(saisie):
    """Accepte « 1 234,56 € », « 1.234,56 » ou « 1234.56 ». Vide donne None."""
    texte = re.sub(r"[\s€]", "", str(saisie if saisie is not None else ""))
    if not texte:
        return None
    if "," in texte:
        texte = texte.replace(".", "").replace(",", ".")
    try:
        montant = float(texte)
    except ValueError:
        raise ValueError(f"Montant illisible : {saisie}")
    if not math.isfinite(montant):
        raise ValueError(f"Montant illisible : {saisie}")
    return montant


def lire_date(saisie):
    try:
        return dt.date.fromisoformat(str(saisie)).isoformat()
    except ValueError:
        raise ValueError("Date attendue au format AAAA-MM-JJ")


def positions(operations, supports):
    """Une ligne par enveloppe et support. Investi = achats moins ventes."""
    fiches = {s["support"]: s for s in supports}
    lignes = {}
    for o in operations:
        cle = (o["classe"], o["enveloppe"], o["etablissement"], o["support"])
        p = lignes.setdefault(cle, {"investi": 0.0, "frais": 0.0, "parts": 0.0, "solde": 0.0})
        p["solde"] += o["montant"]
        p["investi"] += 0 if o["type"] == "Intérêts" else o["montant"]
        p["frais"] += o["frais"]
        p["parts"] += o["parts"]
    resultat = []
    for (classe, enveloppe, etablissement, support), p in sorted(lignes.items()):
        fiche = fiches.get(support, {})
        if classe == "Bourse":
            valeur, categorie = p["parts"] * fiche.get("prix", 0), fiche.get("categorie", "")
        else:
            valeur, categorie = p["solde"], "Épargne"
        resultat.append(
            {
                "classe": classe,
                "enveloppe": enveloppe,
                "etablissement": etablissement,
                "support": support,
                "categorie": categorie or "Non classé",
                "parts": round(p["parts"], 4) if classe == "Bourse" else None,
                "prix": fiche.get("prix") if classe == "Bourse" else None,
                "date_prix": fiche.get("date_prix", ""),
                "investi": round(p["investi"], 2),
                "frais": round(p["frais"], 2),
                "valeur": round(valeur, 2),
            }
        )
    return resultat


def totaux(lignes_positions, avoirs):
    resultat = {c: {"investi": 0.0, "frais": 0.0, "valeur": 0.0} for c in CLASSES}
    for ligne in [*lignes_positions, *avoirs]:
        for champ in ("investi", "frais", "valeur"):
            resultat[ligne["classe"]][champ] += ligne[champ]
    return {c: {k: round(v, 2) for k, v in t.items()} for c, t in resultat.items()}


def placements(avoirs):
    return [a for a in avoirs if a["enveloppe"] not in LIQUIDITES]


def photographier(jour=None):
    """Ajoute à l'historique les totaux du jour. Une seule photo par jour.

    Les liquidités en sont exclues : elles fluctuent au fil des dépenses et
    brouilleraient la courbe de l'épargne placée.
    """
    jour = jour or dt.date.today().isoformat()
    courant = totaux(positions(lire("operations"), lire("supports")), placements(lire("avoirs")))
    garde = [h for h in lire("historique") if h["date"] != jour]
    garde += [{"date": jour, "classe": c, "investi": t["investi"], "valeur": t["valeur"]} for c, t in courant.items()]
    sauver("historique", sorted(garde, key=lambda h: (h["date"], h["classe"])))


def ajouter_operation(d):
    classe, genre = d.get("classe"), d.get("type")
    if genre not in TYPES.get(classe, []):
        raise ValueError("Type d'opération inconnu")
    enveloppe = str(d.get("enveloppe", "")).strip()
    etablissement = str(d.get("etablissement", "")).strip()
    if not enveloppe:
        raise ValueError("Indiquez l'enveloppe (PEA, PER, Livret A…)")
    montant = lire_montant(d.get("montant"))
    if montant is None or montant <= 0:
        raise ValueError("Saisissez un montant positif, le type donne le sens")
    frais = lire_montant(d.get("frais")) or 0.0
    support, parts = "", 0.0
    if classe == "Bourse":
        support = str(d.get("support", "")).strip()
        parts = lire_montant(d.get("parts"))
        if not support or parts is None or parts <= 0:
            raise ValueError("Indiquez le support et le nombre de parts")
    signe = -1 if genre in SORTIES else 1
    operations = lire("operations")
    operation = {
        "id": int(max((o["id"] for o in operations), default=0)) + 1,
        "date": lire_date(d.get("date")),
        "classe": classe,
        "enveloppe": enveloppe,
        "etablissement": etablissement,
        "type": genre,
        "support": support,
        "montant": signe * montant,
        "frais": frais,
        "parts": signe * parts,
    }
    supports = lire("supports")
    if support and support not in {s["support"] for s in supports}:
        # Nouveau support : le cours d'achat sert de cours tant qu'il n'est pas mis à jour.
        supports.append(
            {
                "support": support,
                "code": str(d.get("code", "")).strip(),
                "cotation": str(d.get("cotation", "")).strip(),
                "categorie": str(d.get("categorie", "")).strip() or "Non classé",
                "prix": round((montant - frais) / parts, 4),
                "date_prix": operation["date"],
            }
        )
        sauver("supports", supports)
    sauver("operations", operations + [operation])


def supprimer_operation(identifiant):
    operations = lire("operations")
    garde = [o for o in operations if int(o["id"]) != int(identifiant)]
    if len(garde) == len(operations):
        raise ValueError("Opération introuvable")
    sauver("operations", garde)


def mettre_a_jour_cours(cours, jour):
    """Ne touche que les cours réellement modifiés, pour garder leur date honnête."""
    jour = lire_date(jour)
    supports = lire("supports")
    fiches = {s["support"]: s for s in supports}
    for nom, saisie in cours.items():
        prix = lire_montant(saisie)
        if nom not in fiches:
            raise ValueError(f"Support inconnu : {nom}")
        if prix is None or prix < 0:
            raise ValueError(f"Cours manquant ou négatif : {nom}")
        fiches[nom].update(prix=prix, date_prix=jour)
    sauver("supports", supports)


def symbole(support):
    """La colonne « cotation » de supports.csv prime sur le code boursier."""
    if support.get("cotation"):
        return support["cotation"]
    place, _, code = support.get("code", "").partition(":")
    return code + PLACES[place] if code and place in PLACES else ""


def interroger(nom):
    """Dernier cours connu : (prix, devise, date)."""
    adresse = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(nom)}?range=5d&interval=1d"
    requete = urllib.request.Request(adresse, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(requete, timeout=10) as reponse:
        meta = json.load(reponse)["chart"]["result"][0]["meta"]
    return meta["regularMarketPrice"], meta["currency"], dt.date.fromtimestamp(meta["regularMarketTime"])


def cours_en_euros(nom, source, aujourdhui):
    prix, devise, jour = source(nom)
    if (aujourdhui - jour).days > AGE_MAXIMAL:
        raise ValueError(f"cotation arrêtée au {jour:%d/%m/%Y}")
    if devise == "GBp":
        prix, devise = prix / 100, "GBP"
    if devise != "EUR":
        if devise not in ("USD", "GBP"):
            raise ValueError(f"devise non gérée : {devise}")
        prix /= source(f"EUR{devise}=X")[0]
    return round(prix, 4), jour.isoformat()


def chercher_cours(supports, detenus, source=interroger, aujourdhui=None):
    """Interroge les supports cotés détenus. Renvoie les cours et les refus motivés."""
    aujourdhui = aujourdhui or dt.date.today()
    cours, refus = {}, {}
    for support in supports:
        nom, ticker = support["support"], symbole(support)
        if nom not in detenus or not ticker:
            continue
        try:
            prix, jour = cours_en_euros(ticker, source, aujourdhui)
            ancien = support["prix"]
            if prix <= 0 or (ancien and abs(prix / ancien - 1) > ECART_MAXIMAL):
                raise ValueError(f"cours suspect ({prix} € contre {ancien} €)")
            cours[nom] = (prix, jour)
        except ValueError as erreur:
            refus[nom] = str(erreur)
        except (OSError, KeyError, TypeError, IndexError, ZeroDivisionError):
            refus[nom] = "source injoignable ou réponse illisible"
    return cours, refus


def actualiser_cours(source=interroger, aujourdhui=None):
    with verrou:
        supports = lire("supports")
        detenus = {p["support"] for p in positions(lire("operations"), supports) if p["parts"]}
    cours, refus = chercher_cours(supports, detenus, source, aujourdhui)  # réseau hors verrou
    with verrou:
        supports = lire("supports")
        change = False
        for s in supports:
            if s["support"] in cours and (s["prix"], s["date_prix"]) != cours[s["support"]]:
                s["prix"], s["date_prix"] = cours[s["support"]]
                change = True
        if change:
            sauver("supports", supports)
            photographier()
        return {**etat(), "actualisation": {"mis_a_jour": len(cours), "refus": refus}}


def saisir_avoir(d):
    """Compte courant, parts de crowdfunding, objets : une valeur saisie à la main."""
    nom = str(d.get("nom", "")).strip()
    valeur = lire_montant(d.get("valeur"))
    if not nom or valeur is None:
        raise ValueError("Indiquez le nom et la valeur")
    avoirs = lire("avoirs")
    ancien = next((a for a in avoirs if a["nom"] == nom), None)
    enveloppe = str(d.get("enveloppe") or (ancien or {}).get("enveloppe") or "Autre").strip()
    investi = lire_montant(d.get("investi"))
    if enveloppe in LIQUIDITES:
        investi = valeur
    elif investi is None:
        investi = ancien["investi"] if ancien else valeur
    achat = str(d.get("date_achat") or "").strip()
    nouveau = {
        "nom": nom,
        "classe": "Autres",
        "enveloppe": enveloppe,
        "investi": investi,
        "frais": ancien["frais"] if ancien else 0.0,
        "valeur": valeur,
        "date_valeur": dt.date.today().isoformat(),
        "nature": str(d.get("nature") or (ancien or {}).get("nature") or "").strip(),
        "date_achat": lire_date(achat) if achat else (ancien or {}).get("date_achat") or "",
    }
    sauver("avoirs", [a for a in avoirs if a["nom"] != nom] + [nouveau])


def etat():
    operations, supports, avoirs = lire("operations"), lire("supports"), lire("avoirs")
    lignes = positions(operations, supports)
    return {
        "types": TYPES,
        "positions": lignes,
        "totaux": totaux(lignes, avoirs),
        "operations": sorted(operations, key=lambda o: (o["date"], o["id"]), reverse=True),
        "supports": supports,
        "avoirs": avoirs,
        "historique": lire("historique"),
    }


ACTIONS = {
    "/api/operation": ajouter_operation,
    "/api/supprimer": lambda d: supprimer_operation(d["id"]),
    "/api/cours": lambda d: mettre_a_jour_cours(d["cours"], d["date"]),
    "/api/avoir": saisir_avoir,
}


class Serveur(BaseHTTPRequestHandler):
    def autorise(self):
        """Refuse tout appel qui ne vient pas de la page locale elle-même."""
        port = self.server.server_address[1]
        hotes = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origine = self.headers.get("Origin")
        return self.headers.get("Host") in hotes and (
            origine is None or origine in {f"http://{h}" for h in hotes}
        )

    def repondre(self, code, contenu, type_mime="application/json"):
        corps = contenu if isinstance(contenu, bytes) else json.dumps(contenu).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{type_mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        if not self.autorise():
            return self.repondre(403, {"erreur": "Accès refusé"})
        if self.path == "/":
            return self.repondre(200, (DOSSIER / "page.html").read_bytes(), "text/html")
        if self.path == "/api/etat":
            with verrou:
                return self.repondre(200, etat())
        self.repondre(404, {"erreur": "Introuvable"})

    def do_POST(self):
        if not self.autorise() or self.headers.get("Content-Type") != "application/json":
            return self.repondre(403, {"erreur": "Accès refusé"})
        if self.path == "/api/actualiser":
            return self.repondre(200, actualiser_cours())
        action = ACTIONS.get(self.path)
        if not action:
            return self.repondre(404, {"erreur": "Introuvable"})
        try:
            demande = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with verrou:
                action(demande)
                photographier()
                self.repondre(200, etat())
        except (ValueError, KeyError, TypeError) as erreur:
            self.repondre(400, {"erreur": str(erreur)})

    def log_message(self, *args):
        pass


def principal():
    port = PORT
    if "--demo" in sys.argv:
        # Un port à part : la démonstration tourne à côté de votre tracker.
        port = int(os.environ.get("PATRIMOINE_PORT", "8770"))
        # Une copie jetable : la démonstration ne touche jamais à vos données.
        copie = tempfile.mkdtemp(prefix="patrimoine-demo-")
        shutil.copytree(DOSSIER / "exemple", copie, dirs_exist_ok=True)
        os.environ["PATRIMOINE_DONNEES"] = copie
    adresse = f"http://127.0.0.1:{port}/"
    try:
        serveur = ThreadingHTTPServer(("127.0.0.1", port), Serveur)
    except OSError:
        sys.exit(f"Le port {port} est déjà pris. Le tracker tourne peut-être déjà : {adresse}")
    print(f"Suivi du patrimoine : {adresse}\nCtrl+C pour arrêter.")
    if "--sans-navigateur" not in sys.argv:
        webbrowser.open(adresse)
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    principal()
