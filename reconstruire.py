"""Recalcule historique.csv semaine par semaine à partir des dates réelles.

Opérations et avoirs datés donnent les quantités détenues à chaque date. Les cours
passés viennent de Yahoo (seuls les symboles sont envoyés) ; à défaut, ils sont
interpolés entre les prix payés et le dernier cours connu.

    python3 reconstruire.py [AAAA-MM-JJ]

La date facultative est le début de la courbe ; par défaut, la première opération.
"""

import bisect
import datetime as dt
import json
import shutil
import sys
import urllib.parse
import urllib.request

import tracker



def serie(symbole, convertir=True):
    """Cours de clôture en euros sur deux ans : {date ISO: prix}."""
    adresse = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbole)}?range=2y&interval=1d"
    requete = urllib.request.Request(adresse, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(requete, timeout=15) as reponse:
        donnees = json.load(reponse)["chart"]["result"][0]
    devise = donnees["meta"]["currency"]
    cours = {
        dt.date.fromtimestamp(t).isoformat(): c
        for t, c in zip(donnees.get("timestamp", []), donnees["indicators"]["quote"][0].get("close", []))
        if c
    }
    if devise == "GBp":
        cours, devise = {d: c / 100 for d, c in cours.items()}, "GBP"
    if convertir and devise != "EUR":
        change = serie(f"EUR{devise}=X", convertir=False)
        cours = {d: c / au(change, d) for d, c in cours.items()}
    return cours


def au(cours, jour):
    """Dernier cours connu à cette date (le premier si la série commence après)."""
    dates = sorted(cours)
    return cours[dates[max(bisect.bisect_right(dates, jour) - 1, 0)]]


def interpoler(points, jour):
    dates = sorted(points)
    i = bisect.bisect_right(dates, jour)
    if i == 0 or i == len(dates):
        return points[dates[max(i - 1, 0)]]
    a, b = (dt.date.fromisoformat(dates[k]) for k in (i - 1, i))
    part = (dt.date.fromisoformat(jour) - a) / (b - a)
    return points[dates[i - 1]] + part * (points[dates[i]] - points[dates[i - 1]])


def prix_historiques(supports, operations, aujourdhui):
    resultat = {}
    for fiche in supports:
        nom, ticker = fiche["support"], tracker.symbole(fiche)
        achats = {
            o["date"]: (o["montant"] - o["frais"]) / o["parts"]
            for o in operations
            if o["support"] == nom and o["type"] == "Achat" and o["parts"] > 0 and o["montant"] > 0
        }
        cours = {}
        if ticker:
            try:
                cours = serie(ticker)
            except (OSError, KeyError, TypeError, IndexError, ValueError):
                print("cours indisponibles :", nom)
        # Une série trop courte ne dit rien du passé.
        if len(cours) > 20:
            resultat[nom] = (cours, au)
        else:
            resultat[nom] = ({**achats, aujourdhui: fiche["prix"]}, interpoler)
            print("cours estimés :", nom)
    return resultat


def reconstruire(debut=None):
    aujourdhui = dt.date.today()
    operations, supports, avoirs = (tracker.lire(t) for t in ("operations", "supports", "avoirs"))
    prix = prix_historiques(supports, operations, aujourdhui.isoformat())
    if not operations:
        sys.exit("Aucune opération : rien à reconstruire.")
    historique, jour = [], debut or dt.date.fromisoformat(min(o["date"] for o in operations))
    while jour < aujourdhui:
        date = jour.isoformat()
        passees = [o for o in operations if o["date"] <= date]
        lignes = tracker.positions(passees, supports)
        for p in lignes:
            if p["classe"] == "Bourse" and p["support"] in prix:
                cours, lecture = prix[p["support"]]
                p["valeur"] = p["parts"] * lecture(cours, date) if p["parts"] else 0.0
        detenus = [a for a in tracker.placements(avoirs) if (a.get("date_achat") or a["date_valeur"]) <= date]
        for classe, total in tracker.totaux(lignes, detenus).items():
            historique.append({"date": date, "classe": classe, "investi": total["investi"], "valeur": total["valeur"]})
        jour += dt.timedelta(days=7)
    fichier = tracker.dossier_donnees() / "historique.csv"
    if fichier.exists():
        shutil.copy(fichier, fichier.with_name("historique.avant-reconstruction.csv"))
    tracker.sauver("historique", historique)
    tracker.photographier()


if __name__ == "__main__":
    reconstruire(dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None)
