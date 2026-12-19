# Conception : mémoire des incidents, test du correctif et configuration open source

Date : 17 décembre 2026
Complète le document « Agent SRE Kubernetes : plan de réalisation » (PDF du même jour), appelé ici **le plan**. Tout ce que ce document ne change pas reste tel que le plan le décrit.

## 1. Intention

L'agent du plan enquête sur une alerte, rend un diagnostic et propose un correctif par PR. Deux limites restent :

1. **Il repart de zéro à chaque incident.** Or chaque entreprise a des pannes qui reviennent et qui lui sont propres (une dépendance fragile, une limite mal réglée, un déploiement qui casse toujours de la même façon). L'agent doit pouvoir s'appuyer sur les incidents passés pour les reconnaître plus vite.
2. **Le correctif proposé est une supposition.** Le relecteur doit croire l'agent sur parole. L'agent doit **montrer** que le correctif marche : reproduire la panne dans un environnement de test, appliquer le correctif, constater que la panne disparaît, et joindre cette preuve à la PR.

Le code sera publié en **open source** pour que d'autres l'utilisent. Il doit donc être simple à installer, bien structuré et configurable, avec une prise en main rapide.

## 2. Objectifs, non-objectifs, anti-objectifs

**Objectifs**
- Mémoire des incidents, **désactivée par défaut**, activable par une ligne de configuration.
- Test avant/après du correctif, **activé par défaut quand une cible de test est configurée**, désactivable par une ligne.
- Un seul fichier de configuration, validé au démarrage, avec des valeurs par défaut documentées.
- Des briques interchangeables (stockage de la mémoire, cible de test) derrière de petites interfaces, pour qu'un utilisateur branche les siennes sans toucher au cœur.

**Non-objectifs (v1)**
- Recherche sémantique dans la mémoire (pas de base vectorielle ni d'embeddings).
- Tester les pannes applicatives sans correctif Git (pannes 01 à 05 du plan).
- Reproduire tout l'environnement de prod (observabilité complète, charge réelle) dans le test.
- Partage de mémoire entre plusieurs clusters ou entreprises.

**Anti-objectifs (échec même si ça « marche »)**
- L'agent obtient un droit d'écriture, direct ou indirect, sur la prod.
- La mémoire devient une porte d'entrée durable pour une consigne injectée dans un log.
- La mémoire gonfle les scores d'évaluation (l'agent « se souvient de la réponse »).
- Un incident ou un log d'une entreprise se retrouve dans le dépôt public.
- L'installation demande de configurer les options pour simplement démarrer.

## 3. Contraintes

- **L'agent reste sans outil d'écriture** (les 4 barrières du plan restent intactes). Toute écriture (mémoire, environnement de test, PR) est faite par l'orchestrateur, du code Python classique, avec ses propres droits.
- **Machine du labo : 16 Go de RAM**, dont environ 6 Go pour l'application de démonstration. Aucune seconde copie complète de l'application n'est possible.
- **Budget API** du plan : 60 à 100 $ ; plafond de 1 $ par enquête. Le test du correctif ne consomme pas de tokens (il est fait par l'orchestrateur), la mémoire en ajoute un peu (résultats de recherche).
- **Pas d'échéance en temps** : la qualité passe avant la vitesse. Le travail avance par étapes, chacune avec un critère de fin (voir § 9).
- **Coût en tokens** : la mémoire doit en faire gagner, en évitant de reconcevoir un correctif déjà connu (§ 6.3), sans jamais sauter l'analyse.

## 4. Approches envisagées

### Mémoire

| Approche | Avantages | Limites |
|---|---|---|
| **Un fichier YAML par incident tranché, dans un dossier ou un dépôt Git (retenue)** | Lisible et corrigeable à la main ; supprimer un fichier efface une leçon fausse ; versionnable ; aucune dépendance | Recherche par étiquettes et mots-clés, pas par sens ; suffisant jusqu'à quelques centaines d'incidents |
| SQLite + recherche plein texte | Un fichier, rapide, des milliers d'incidents | Opaque sans outil dédié pour relire ou corriger |
| Base vectorielle | Recherche sémantique | Dépendance lourde ; fournisseur d'embeddings en plus de Claude ; freine l'adoption |

**Choix de l'utilisateur : fichiers YAML.** Raison : dans une entreprise, il faut pouvoir relire et corriger ce que l'agent « croit savoir ». Une interface de stockage permet d'ajouter SQLite plus tard.

### Test du correctif

| Approche | Avantages | Limites |
|---|---|---|
| **Cibles de test interchangeables : `preprod` et `ephemeral` (retenue)** | Marche en labo comme en entreprise, y compris quand l'agent tourne dans Kubernetes ; léger | vcluster est une dépendance de plus ; un compte séparé, limité aux espaces de test, est nécessaire |
| Cluster kind créé à la volée, seulement | Isolation totale, simple en labo | Inutilisable quand l'agent est installé dans un cluster (chart Helm) ; démarrage lent |
| Espace jetable dans le cluster de prod | Le moins de ressources | Droits d'écriture sur la prod : contraire à la barrière n°1. **Écartée.** |

**Choix de l'utilisateur : cibles interchangeables.** Preuve demandée : **avant/après** (la panne est reproduite, puis disparaît avec le correctif). Les variantes plus faibles (« le correctif s'applique ») et plus lourdes (« l'alerte reste éteinte sous charge ») ont été écartées.

## 5. Configuration (`sre-agent.yaml`)

Un seul fichier, validé au démarrage (modèle Pydantic). Toute valeur absente prend sa valeur par défaut ; une clé inconnue est une erreur claire, avec le nom de la clé fautive. Les secrets (clé API, jeton GitHub, kubeconfigs) ne sont **jamais** dans ce fichier : ils viennent de variables d'environnement ou de Secrets Kubernetes, référencés par leur nom.

Forme visée (valeurs par défaut) :

```yaml
cluster:
  kubeconfig_env: KUBECONFIG          # accès lecture seule du serveur MCP
  namespaces: [otel-demo]

agent:
  model: claude-sonnet-5-5
  max_turns: 30
  max_budget_usd: 1.0

gitops:
  repo: <owner>/sre-lab-gitops
  branch: main
  allowed_paths: ["otel-demo/**"]     # fichiers qu'un correctif peut toucher

memory:
  enabled: false
  backend: files                      # seul backend v1
  path: ./memory/incidents            # hors du dépôt public
  max_results: 5
  poll_minutes: 5                     # suivi des PR en attente
  git_repo: ""                        # dépôt privé facultatif pour sauvegarder

testing:
  enabled: true                       # sans effet si target est vide
  target: ""                          # "", "preprod" ou "ephemeral"
  timeout_minutes: 10
  on_fix_failed: no_pr                # no_pr | draft_pr
  fixtures: []                        # manifestes de test fournis par l'utilisateur
  dependencies: {}                    # pré-rempli pour OpenTelemetry Demo
  preprod:
    kubeconfig_env: SRE_TEST_KUBECONFIG
    namespace_prefix: sre-test-
  ephemeral:
    host_kubeconfig_env: SRE_TEST_KUBECONFIG
    namespace_prefix: sre-test-
```

Commande `sre-agent init` : écrit un `sre-agent.yaml` commenté avec ces valeurs, pour que l'utilisateur n'ait que le dépôt GitOps à renseigner. Commande `sre-agent config check` : valide le fichier et teste chaque accès (cluster en lecture, dépôt, cible de test si active).

## 6. Mémoire des incidents

### 6.1 Ce qui est stocké

Un fichier par incident tranché : `memory/incidents/AAAA-MM-JJ-<composant>-<id court>.yaml`.

```yaml
id: 2026-12-20-checkout-7f3a
date: 2026-12-20T14:02:00Z
alerte: KubePodCrashLooping           # nom de la règle d'alerte
composant: checkout
categorie: limite_memoire            # catégorie de cause, liste fermée (§ 6.3)
cause: Limite mémoire trop basse : OOMKilled en boucle
signaux: [OOMKilled, restarts_en_hausse]
correctif: "otel-demo/values.yaml : memory 10Mi → 32Mi"
patch: |                              # diff exact du correctif fusionné, taille limitée
  --- a/otel-demo/values.yaml
  +++ b/otel-demo/values.yaml
  ...
verdict: confirme                     # confirme | rejete
raison_humaine: ""                    # texte court saisi par l'humain, facultatif
pr: https://github.com/<owner>/sre-lab-gitops/pull/12
test: prouve                          # prouve | non_reproduit | echec | non_teste
```

Champs construits **uniquement** à partir des champs structurés du diagnostic et de la décision humaine. Textes libres limités à 300 caractères, passés par le même masquage des données sensibles que le serveur MCP.

### 6.2 Quand un incident entre en mémoire

L'agent ne l'écrit jamais. L'orchestrateur l'enregistre **après la décision humaine** :
- **Diagnostic avec PR** : PR fusionnée → `confirme` ; PR fermée sans fusion → `rejete`.
- **Diagnostic sans PR** (pannes applicatives) : l'humain tranche avec `sre-agent incident confirm <id>` ou `sre-agent incident reject <id> --raison "..."`. Sans décision, rien n'est enregistré. *(Choix de conception : c'est le moyen le plus simple de garder la règle « seul un incident tranché entre en mémoire » pour les incidents sans PR.)*

Les incidents `rejete` sont gardés : ils apprennent à l'agent quelle piste était fausse.

**Suivi des PR** *(choix de conception)* : pas de webhook GitHub en v1, pour ne pas exiger de point d'entrée exposé sur Internet. L'orchestrateur garde les PR en attente dans `memory/pending/` (un fichier par PR) et interroge l'API GitHub toutes les 5 minutes (`memory.poll_minutes`). `sre-agent incident sync` force la vérification à la main. L'orchestrateur est un processus de longue durée (il reçoit déjà les alertes).

**Emplacement une fois installé dans un cluster** *(choix de conception)* : le serveur MCP et l'orchestrateur tournent dans le même pod. Un volume persistant (PVC, ReadWriteOnce, une seule réplique) est monté en lecture-écriture pour l'orchestrateur et en **lecture seule** pour le serveur MCP. Si `memory.git_repo` est défini, l'orchestrateur pousse aussi chaque incident dans ce dépôt privé, ce qui sert de sauvegarde et de relecture.

### 6.3 Comment l'agent s'en sert

Un 7ᵉ outil MCP en lecture seule, présent seulement si `memory.enabled` : `search_past_incidents(composant?, alerte?, mots_cles?)`. Il renvoie au plus `max_results` incidents, du plus récent au plus ancien, filtrés par composant et nom d'alerte, puis classés par mots-clés communs avec les signaux.

Une enquête avec mémoire suit trois règles voulues par l'utilisateur.

**1. L'analyse est toujours faite.** Même si l'incident ressemble à un incident connu, l'agent enquête sur l'état actuel : une même alerte peut venir d'une autre cause. L'agent consulte la mémoire au début, puis vérifie ses pistes avec les outils en direct. Un incident passé est **une piste, pas une preuve** : le champ `preuves` ne cite que des résultats d'outils lus pendant l'enquête en cours. Le contenu de la mémoire est traité comme une donnée non fiable, au même titre que les logs.

**2. Une récurrence est toujours signalée à l'humain.** Dès qu'un incident confirmé passé porte sur le même composant et la même catégorie de cause, le diagnostic contient un bloc `recurrence`, affiché en tête de la PR et du diagnostic :

```json
"recurrence": {
  "incidents": ["2026-11-02-checkout-1c9e", "2026-12-20-checkout-7f3a"],
  "nombre": 3,
  "premiere_fois": "2026-11-02",
  "piste_amont": "La limite de checkout est réduite à chaque mise à jour du chart : figer la valeur dans values.yaml commun"
}
```

Le message à l'humain dit clairement : « 3ᵉ occurrence depuis le 2 novembre, un problème en amont est probable ». `piste_amont` est facultatif : c'est l'hypothèse de l'agent sur ce qui fait revenir la panne, à vérifier par l'humain. Une récurrence est signalée même quand la cause actuelle se révèle différente (« même symptôme, autre cause cette fois »).

**3. Si la cause est identique, la solution passée est réutilisée.** Quand l'enquête montre la même cause qu'un incident confirmé, l'agent ne rédige pas de nouveau correctif : il rend `"correctif": {"reutilise": "<id>"}`. Cela évite la phase la plus coûteuse en tokens (concevoir et écrire le correctif). L'orchestrateur vérifie mécaniquement avant d'accepter la réutilisation :
- même composant et même `categorie` que l'incident cité, et cet incident est `confirme` ;
- le `patch` stocké s'applique proprement sur l'état Git actuel **et change quelque chose**. S'il ne change rien (le correctif passé est déjà en place et la panne revient quand même), la réutilisation est refusée ;
- si une vérification échoue, l'orchestrateur relance l'agent pour la phase de correctif normale, en lui disant pourquoi.

Le correctif réutilisé passe ensuite par les mêmes contrôles que les autres (fichiers autorisés, YAML, rendu Helm, test avant/après si actif). La PR indique « correctif repris de l'incident <id> ».

**Catégories de cause.** Pour que « même cause » soit vérifiable par du code et pas seulement par l'agent, le diagnostic porte un champ `categorie` pris dans une liste fermée, extensible par configuration : `limite_memoire`, `limite_cpu`, `image_introuvable`, `variable_erronee`, `replicas`, `config_manquante`, `dependance_injoignable`, `fuite_memoire`, `contention`, `erreur_applicative`, `autre`. *(Choix de conception.)*

Le diagnostic garde aussi le champ `incidents_similaires` (liste d'`id`) pour que le relecteur voie ce qui a orienté l'agent.

### 6.4 Évaluation

- `make eval` et ITBench-AA tournent **toujours mémoire coupée**. Le tableau principal reste comparable à la référence du plan.
- Mesure séparée `make eval-memory`, sur des **variantes** des pannes et non sur les mêmes pannes *(choix de conception, pour que le gain mesuré soit honnête)* :
  - série 1 mémoire vide sur les 10 pannes du plan ; leurs incidents sont tranchés par la vérité de `evals/faults/` ;
  - série 2 sur des variantes : même catégorie de cause sur un autre composant ou avec d'autres valeurs (par exemple une limite mémoire trop basse sur `cart`) ;
  - plus des **pièges** : même symptôme et même composant qu'un incident connu, mais une autre cause (par exemple `checkout` en OOMKilled à cause d'une fuite mémoire et non de la limite). Ils vérifient que l'agent ne réutilise pas une solution à tort.
- Mesures publiées : justesse, durée et coût avec et sans mémoire, taux de récurrences signalées, taux de réutilisations correctes, et **réutilisations à tort** (objectif : 0).

### 6.5 Confidentialité

`memory.path` est hors du dépôt public par défaut et ajouté au `.gitignore`. En entreprise, l'utilisateur peut pointer vers un dépôt Git privé ; l'orchestrateur y pousse alors un commit par incident.

## 7. Test du correctif (avant/après)

### 7.1 Quand

Seulement pour un diagnostic qui propose un correctif Git, après les vérifications du plan (fichiers autorisés, YAML valide, rendu Helm, taille) et avant l'ouverture de la PR. Si `testing.enabled` est faux ou `testing.target` est vide, l'étape est sautée et la PR l'indique (`test : non_teste`).

### 7.2 Déroulé

1. **Créer** l'environnement : espace de noms `sre-test-<id>` sur la préprod, ou vcluster `sre-test-<id>` sur le cluster hôte.
2. **Rendre** le chart à l'état fautif (la tête actuelle de `gitops.branch`) et ne garder que le composant fautif et ses dépendances directes (§ 7.4).
3. **Déployer** cet état « avant » et attendre au plus la moitié de `timeout_minutes`.
4. **Vérifier le symptôme** (§ 7.3). S'il n'apparaît pas → verdict `non_reproduit`, aller en 8.
5. **Appliquer** le correctif (rendu avec le correctif proposé) et attendre.
6. **Vérifier** que le symptôme a disparu et que les pods sont prêts. Oui → `prouve` ; non → `echec`.
7. **Collecter les preuves** : statut des pods, événements, extraits de logs avant et après, durées.
8. **Détruire** l'environnement, dans tous les cas, y compris en erreur.

### 7.3 Vérifications de symptôme

L'orchestrateur choisit les vérifications à partir du nom de l'alerte et du type de cause. Chaque vérification est une petite fonction Python, enregistrée dans un registre, que l'utilisateur peut compléter :

| Vérification | Couvre (pannes du plan) |
|---|---|
| Conteneur terminé `OOMKilled` / redémarrages | 06 |
| Pod en `ImagePullBackOff` / `ErrImagePull` | 07 |
| Erreurs de connexion vers une dépendance dans les logs, ou sonde HTTP/gRPC | 08 |
| Service sans endpoint prêt | 09 |
| Pod en `CreateContainerConfigError` | 10 |

Les vérifications lisent l'état Kubernetes et les logs ; le test ne déploie ni Prometheus ni OpenSearch.

### 7.4 Ce qui est déployé

Le composant touché par le correctif, plus ses dépendances directes. En v1, les dépendances viennent d'une table dans la configuration (`testing.dependencies: {checkout: [payment, cart, ...]}`), pré-remplie pour OpenTelemetry Demo. Cela garde l'empreinte mémoire du test à quelques centaines de Mo.

**Ressources que le rendu Helm ne produit pas** *(choix de conception)* :
- Les objets à l'échelle du cluster (ClusterRole, webhooks, CRD) sont retirés du rendu ; ils ne sont pas testés.
- Les Secrets référencés mais absents sont créés avec des **valeurs factices** (jamais lues depuis la prod), sauf si l'utilisateur fournit ses propres fichiers de test dans `testing.fixtures` (liste de manifestes appliqués avant l'état « avant »).
- Une ressource manquante est un défaut de l'environnement, pas de la panne, **sauf si le correctif porte précisément sur elle** (cas de la panne 10, où la ConfigMap absente fait partie de l'état Git). Si un pod échoue pour une autre raison que le symptôme attendu, le verdict est `environnement_incomplet`, traité comme `non_reproduit` pour la PR, avec la cause affichée.

### 7.5 Résultat et PR

| Verdict | Effet |
|---|---|
| `prouve` | PR ouverte avec une section « Test avant/après » : symptôme constaté, puis disparu, preuves et durées |
| `non_reproduit` ou `environnement_incomplet` | PR ouverte avec un avertissement visible : la panne n'a pas pu être reproduite en test, et pourquoi |
| `echec` | Selon `on_fix_failed` : pas de PR (défaut), le diagnostic et les preuves du test sont rendus ; ou PR en brouillon |
| `non_teste` | PR ouverte, avec la mention « non testé » |

Le verdict est aussi écrit dans la mémoire (`test:`) et compté dans l'évaluation : nouvelle mesure **« Correctifs prouvés »** (pannes 06 à 10, objectif de départ 12 sur 15).

### 7.6 Sécurité

- Le test utilise un accès **séparé** (`SRE_TEST_KUBECONFIG`), donné à l'orchestrateur seul, jamais au serveur MCP ni à l'agent.
- Les droits de ce compte sont limités aux espaces `sre-test-*` (préprod) ou à la création de vcluster sur le cluster hôte.
- Garde-fou au démarrage : si le serveur API de la cible de test est le même que celui de `cluster`, l'orchestrateur refuse de démarrer, sauf si `testing.allow_same_cluster: true` est explicitement posé.
- Chaque ressource de test porte une étiquette `sre-agent/test-id` et une date d'expiration ; un nettoyage au démarrage de l'orchestrateur supprime les restes de plus de `2 × timeout_minutes`.
- Les images utilisées en test sont celles du rendu Helm ; rien d'autre n'est tiré.

### 7.7 Dans le labo

La prod du labo est le cluster kind `sre-lab`. La cible de test est un **second cluster kind léger, `sre-test`**, avec la cible `preprod` (pas besoin de vcluster dans le labo). `make test-up` / `make test-down` le gèrent. La cible `ephemeral` (vcluster) est testée sur `sre-test` comme hôte.

## 8. Structure open source

Ajouts à la structure du dépôt du plan :

```
src/
  sre_agent/config.py         # modèle Pydantic de sre-agent.yaml
  sre_agent/cli.py            # init, config check, incident confirm/reject, run
  sre_mcp/tools/memory.py     # search_past_incidents (lecture seule)
  orchestrator/memory/        # interface MemoryStore + backend files
  orchestrator/testing/       # interface TestTarget, cibles preprod et ephemeral,
                              # registre des vérifications de symptôme
examples/sre-agent.yaml       # configuration commentée
docs/options/memoire.md
docs/options/test-correctif.md
```

Interfaces visées :
- `MemoryStore` : `save(incident)`, `search(composant, alerte, mots_cles, limite)`, `list()`, `delete(id)`.
- `TestTarget` : `create(test_id)`, `apply(manifests)`, `run_checks(checks)`, `collect_evidence()`, `destroy()`.

Le README commence par un démarrage en 3 commandes sans aucune option active, puis une section par option.

## 9. Ordre de réalisation

Décision de l'utilisateur : **pas d'échéance en temps**. On avance à notre rythme et chaque étape est faite correctement avant de passer à la suivante. Les « semaines » du plan deviennent des **étapes**, chacune avec son critère de fin.

| Étape | Contenu | Finie quand |
|---|---|---|
| 1 à 4 | Inchangées (labo, agent, évaluation, correctif par PR), plus le fichier de configuration dès l'étape 2 | Critères du plan |
| 5 | Test du correctif : cluster `sre-test`, cible `preprod`, vérifications 06 à 10, section PR | Les pannes 06 à 10 donnent `prouve`, et un correctif volontairement faux donne `echec` |
| 6 | Mémoire : stockage, catégories, outil MCP, récurrence, réutilisation, `incident confirm/reject/sync` | Une panne rejouée est signalée comme récurrente ; une cause identique réutilise le correctif ; un piège ne le réutilise pas |
| 7 | Évaluation de la mémoire : variantes, pièges, `make eval-memory` | Tableau daté avec et sans mémoire, réutilisations à tort comprises |
| 8 | Cible `ephemeral` (vcluster) | Les pannes 06 à 10 donnent `prouve` sur vcluster |
| 9 | Exploitation (ancienne semaine 5) | Critère du plan |
| 10 | Publication (ancienne semaine 6), avec les résultats des deux options | Critère du plan |

## 10. Laissé au constructeur

- Le détail des noms de champs, des messages d'erreur et des options CLI, tant que les comportements ci-dessus sont tenus.
- L'algorithme de classement exact de `search_past_incidents`.
- La façon d'extraire du rendu Helm le composant et ses dépendances.
- Les délais d'attente de chaque phase du test, dans la limite de `timeout_minutes`.
- Le contenu des sondes HTTP/gRPC pour la panne 08.
