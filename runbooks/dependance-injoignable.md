---
name: dependance-injoignable
description: Un service échoue parce qu'une dépendance ne répond pas — erreurs de connexion dans les logs ou les traces, service sans endpoint.
---
# Dépendance injoignable

## Confirmer le symptôme
1. search_logs sur le service en erreur : chercher `connection refused`, `no such host`, `timeout`,
   `unavailable`, `deadline exceeded`. Noter l'adresse et le port cités dans le message.
2. get_traces sur le service avec errors_only : les spans en erreur montrent l'appel qui échoue et le service
   appelé. La trace dit souvent mieux que les logs quelle dépendance est en cause.

## Qui est fautif : l'appelant ou l'appelé ?
3. L'adresse appelée est-elle la bonne ? Regarder dans le détail du déploiement de l'appelant les variables
   d'environnement qui donnent l'adresse et le port de la dépendance (par exemple `*_ADDR`, `*_HOST`,
   `*_PORT`). Une adresse ou un port faux désigne l'appelant : c'est sa configuration qu'il faut corriger.
4. La dépendance existe-t-elle et a-t-elle des endpoints ? get_resources sur le service Kubernetes et ses
   endpoints. Un service sans endpoint veut dire qu'aucun pod prêt ne correspond à son sélecteur : regarder
   alors les pods de la dépendance (crash, réplicas à zéro, sélecteur faux).
5. La dépendance est-elle saine ? Ses propres logs, ses métriques et ses redémarrages. Une dépendance qui
   répond lentement donne des timeouts chez l'appelant : la cause est chez elle.

## Distinguer
- `connection refused` : l'adresse résout mais rien n'écoute sur ce port (mauvais port, pod absent).
- `no such host` : le nom du service est faux ou le service n'existe pas.
- `timeout` / `deadline exceeded` : la dépendance est joignable mais trop lente, ou un réseau filtre.

## Trouver le changement
6. get_recent_changes : une variable d'adresse ou de port modifiée, un service renommé ou un port changé.

## Preuves attendues
- Le message d'erreur copié depuis les logs ou la trace, avec l'adresse appelée.
- La variable d'environnement de l'appelant, ou l'état des endpoints de la dépendance.
- Le commit en cause, s'il existe.
