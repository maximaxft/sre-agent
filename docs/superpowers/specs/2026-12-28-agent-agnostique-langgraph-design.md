# Conception : un agent indépendant du modèle, écrit avec LangGraph

Date : 28 décembre 2026
Complète le plan PDF et `2026-12-17-memoire-et-test-correctif-design.md`. Remplace, dans le plan PDF, le choix « Agent : Claude Agent SDK en Python » et la troisième barrière de sécurité telle qu'elle y est écrite. Tout le reste est inchangé.

## 1. Intention

Le projet est publié en open source. Un devops qui le récupère doit pouvoir **choisir son modèle** (Claude, Gemini, OpenAI, un modèle local…), **mettre sa clé, et que tout fonctionne**, sans toucher au code. L'agent est donc écrit avec **LangGraph**, qui pilote n'importe quel modèle à travers les intégrations LangChain.

## 2. Objectifs, non-objectifs, anti-objectifs

**Objectifs**
- Le modèle se choisit par une ligne de `sre-agent.yaml` : `agent.model: "<fournisseur>:<modèle>"`.
- `sre-agent init` repère la clé déjà présente dans l'environnement et propose le modèle qui va avec.
- Un seul moteur d'agent, LangGraph, pour tous les modèles.
- Les mêmes protections quel que soit le modèle.

**Non-objectifs**
- Garder le Claude Agent SDK en second moteur (option 2, écartée par l'utilisateur).
- Garantir la même justesse avec tous les modèles : l'étape 3 la mesure modèle par modèle.
- Router entre plusieurs modèles dans une même enquête.

**Anti-objectifs**
- Un modèle obtient un outil d'écriture, ou un outil qui n'est pas dans la liste.
- Un diagnostic mal formé est accepté parce que le modèle est faible.
- L'installation de base tire les bibliothèques de tous les fournisseurs.

## 3. Approches envisagées

| Approche | Avantages | Limites |
|---|---|---|
| **LangGraph seul, Claude devient un fournisseur parmi d'autres (retenue)** | Un seul moteur à maintenir et à expliquer ; n'importe quel modèle | On réécrit nous-mêmes la boucle et les garde-fous que le SDK de Claude donnait |
| Deux moteurs au choix (Claude Agent SDK et LangGraph) | Comparaison directe des deux moteurs, comme l'option du PDF | Deux fois plus de code ; le SDK ne marche qu'avec Claude |

**Choix de l'utilisateur : LangGraph seul.**

## 4. Ce qui change

### 4.1 Modèle et clé

- `agent.model` vaut `"anthropic:claude-sonnet-5-5"` par défaut (modèle du PDF). Le fournisseur se lit avant le `:`.
- Chaque fournisseur s'installe en option : `pip install sre-agent[anthropic]`, `[google]`, `[openai]`, `[ollama]`. L'installation de base n'en contient aucun. Si le paquet du fournisseur choisi manque, l'erreur donne la commande à lancer.
- Chaque fournisseur lit **sa variable d'environnement habituelle** (`ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY` ; aucune pour Ollama). Une table dans le code relie chaque fournisseur à sa variable. `sre-agent config check` vérifie que la bonne est définie, sans jamais afficher sa valeur. Pour un fournisseur absent de la table, il prévient qu'il ne peut pas vérifier.
- `sre-agent init` regarde quelles clés sont définies. Il écrit le modèle par défaut du premier fournisseur trouvé, dans cet ordre : Anthropic, OpenAI, Google, et Ollama s'il répond en local. Il dit lequel il a choisi. Sans clé, il garde le défaut et explique quoi définir.
- La clé est lue dans l'environnement ou dans `.env` (ignoré par Git), jamais dans `sre-agent.yaml`.

### 4.2 Limites par enquête

- `agent.max_turns: 30` : nombre d'allers-retours du modèle, appliqué par la limite de récursion de LangGraph.
- `agent.max_tokens: 400000` *(choix de conception)* : total des jetons d'entrée et de sortie, compté après chaque réponse du modèle. Au-delà, l'enquête s'arrête et est notée `echec`.
- `agent.max_budget_usd: 1.0` : appliqué seulement si `agent.pricing` donne les tarifs du modèle (`input_per_mtok`, `output_per_mtok`, en dollars). Le coût de chaque enquête est alors calculé et enregistré. Le fichier rempli par `init` contient les tarifs du modèle par défaut de chaque fournisseur connu, avec la date du relevé.

### 4.3 Sécurité : la troisième barrière

L'ancienne barrière était un hook du Claude Agent SDK qui refusait les outils intégrés de Claude Code. Avec LangGraph, **l'agent n'a aucun outil intégré** : il n'a que ce que le code lui donne. La barrière devient :
- **Liste exacte :** l'agent reçoit les outils du serveur MCP dont le nom est dans `TOOL_NAMES`, plus `read_runbook`. Si le serveur expose un outil inattendu, l'enquête refuse de démarrer.
- **Contrôle de chaque appel :** un nœud du graphe vérifie chaque appel d'outil demandé par le modèle avant de l'exécuter. Un nom hors de la liste est refusé, et le refus est enregistré dans `calls.jsonl`.

Les barrières 1 (compte Kubernetes en lecture seule), 2 (serveur MCP sans écriture, avec masquage) et 4 (GitHub) sont inchangées.

### 4.4 Runbooks

- Les runbooks ne sont plus des « skills » propres à Claude. Ce sont des fichiers Markdown, `runbooks/<nom>.md`, dont l'en-tête porte `name` et `description`.
- La consigne système liste leurs noms et descriptions. L'outil `read_runbook(name)` renvoie le contenu d'un runbook.
- L'agent ne peut lire aucun autre fichier. La règle du PDF « démarrer dans un dossier qui ne contient que `.claude/` » devient sans objet, puisque l'agent n'a pas d'outil de fichiers : `evals/` lui reste inaccessible.

### 4.5 Diagnostic structuré

- Quand le modèle a fini d'enquêter, le graphe lui demande le diagnostic au format du schéma Pydantic, par la sortie structurée du fournisseur ou, à défaut, par un appel d'outil forcé.
- Le diagnostic est validé par `parse_diagnosis`. S'il est invalide, le modèle reçoit l'erreur et peut corriger **une fois**. Au deuxième échec, l'enquête est notée `invalide`, avec la réponse brute conservée.
- La vérification des preuves (extrait copié mot pour mot d'un vrai résultat d'outil) est inchangée.

### 4.6 Confidentialité

Le README préviendra que certaines offres gratuites, dont celle de Gemini, autorisent le fournisseur à réutiliser les données envoyées. C'est sans risque sur le labo, mais à éviter pour les logs d'une entreprise. Aucun code n'en dépend.

## 5. Effets sur le reste

- **Étape 2 (plan en cours) :** les tâches 1 (configuration), 9 (agent), 10 (orchestrateur) et 11 (recette) changent. Les tâches 2 à 8 (outils, masquage, compte lecteur, serveur MCP, diagnostic) sont inchangées.
- **Étape 3 :** le tableau d'évaluation porte une colonne par modèle. La « référence » du PDF (même modèle avec un shell en lecture seule) reste à faire, avec le même moteur.
- **Étape 5 :** la traçabilité OpenTelemetry s'appuiera sur les rappels de LangChain plutôt que sur le SDK de Claude.
- **Option LangGraph du PDF :** elle est absorbée par ce choix.

## 6. Laissé au constructeur

- La forme exacte du graphe (agent ReAct préconstruit ou graphe écrit à la main), tant que le contrôle de chaque appel, les limites et la correction unique du diagnostic sont tenus.
- Le choix entre sortie structurée et appel d'outil forcé, selon ce que le fournisseur permet.
- Les versions minimales des bibliothèques, vérifiées au moment de l'installation.
