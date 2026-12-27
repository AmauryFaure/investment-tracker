# Suivi de patrimoine

Un tableau de bord **local** pour suivre livrets, PEA, compte-titres, assurance vie,
PER et placements participatifs, support par support.

Aucune connexion à vos banques, aucun compte à créer, aucune dépendance à installer.
Vos données restent dans des fichiers CSV sur votre machine.

## Démarrer

Il faut Python 3.9 ou plus récent et un navigateur récent (Chrome 117, Firefox 119,
Safari 17.4 ou plus).

```bash
git clone https://github.com/AmauryFaure/suivi-patrimoine.git
```

```bash
cd suivi-patrimoine
```

Pour découvrir avec des données fictives (une copie jetable, rien n'est gardé) :

```bash
python3 tracker.py --demo
```

La démo s'ouvre sur <http://127.0.0.1:8770>, sans gêner un tracker déjà lancé.

Pour commencer avec les vôtres :

```bash
python3 tracker.py
```

La page s'ouvre sur <http://127.0.0.1:8765>. Ctrl+C arrête le serveur.
Sur macOS, un double-clic sur `Patrimoine.command` suffit.

## Ce qu'on y trouve

- **Vue d'ensemble** : total, évolution dans le temps, répartition.
- **Par support** : un même fonds cumulé sur plusieurs comptes, avec ses frais.
- **Par compte** : totaux par compte et par nature de placement.
- **Opérations** : achats, ventes, versements, retraits, intérêts, avec filtres.
- **Mise à jour** : cours saisis à la main, compte courant et autres avoirs.

## Saisir ses placements

1. **Livrets** : *Opérations* → *Nouveau compte…* → classe « Épargne ». Commencez par
   un versement égal au solde actuel.
2. **Titres** : classe « Bourse », une opération par achat ou vente. *Montant* est ce
   qui a été débité, frais compris ; *Dont frais* isole la part des frais.
3. **Le reste** (compte courant, crowdfunding, objets) : *Mise à jour* → *Compte
   courant et autres avoirs*. Les types « Compte courant » et « Espèces » comptent
   dans le total mais pas dans la courbe.

## Cours automatiques

Indiquez un **symbole Yahoo Finance** à la création d'un support (`AIR.PA` pour une
action à Paris ; pour un fonds, cherchez son ISIN sur Yahoo Finance, le symbole
ressemble souvent à `0P….F`). Vous pouvez aussi remplir la colonne `cotation` de
`donnees/supports.csv`.

À l'ouverture de la page, ces symboles (et eux seuls, jamais vos montants) sont
envoyés à Yahoo Finance, source gratuite et non officielle. Les cours en USD et GBP
sont convertis en euros. Un cours vieux de plus de 10 jours, ou qui s'écarte de plus
de 30 % du précédent, est refusé et signalé. Sans symbole, le support reste manuel et
rien n'est envoyé.

## Refaire la courbe

Chaque enregistrement ajoute un point à la date du jour. Après avoir saisi des
opérations passées, recalculez la courbe semaine par semaine :

```bash
python3 reconstruire.py
```

Sans cours historique disponible, la valeur est estimée entre le prix payé et le
dernier cours connu. L'ancien historique est conservé à côté.

## Vos données

Tout est dans `donnees/`, ignoré par git :

| Fichier | Contenu |
|---|---|
| `operations.csv` | le journal des opérations |
| `supports.csv` | catégorie, dernier cours et symbole de chaque support |
| `avoirs.csv` | compte courant et autres avoirs |
| `historique.csv` | totaux par classe et par date |

La version précédente de chaque fichier est gardée en `.bak`. Les fichiers ne sont
**pas chiffrés** : protégez votre session et ne les versionnez pas. La variable
`PATRIMOINE_DONNEES` permet de les placer ailleurs, `PATRIMOINE_PORT` de changer de
port.

Le serveur n'écoute que sur `127.0.0.1` et refuse les requêtes venant d'un autre site.
Il n'a pas de mot de passe : ne l'exposez pas sur un réseau.

## Tests

```bash
python3 -m unittest
```

## Avertissement

Outil de suivi personnel, sans garantie. Il ne donne aucun conseil financier ou
fiscal, et ses chiffres ne remplacent pas vos relevés.

## Licence

[MIT](LICENSE)
