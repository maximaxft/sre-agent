---
name: deploiement-bloque
description: Déploiement qui n'avance pas — ImagePullBackOff, CreateContainerConfigError, réplicas à zéro, nouveaux pods jamais prêts.
---
# Déploiement bloqué

## Confirmer le symptôme
1. get_resources sur le déploiement : comparer `replicas`, `ready`, `updated` et `available`.
   Un rollout bloqué a des réplicas mis à jour qui ne deviennent jamais prêts.
2. get_resources sur les pods du service : repérer les pods récents en attente et leur raison d'attente.
3. get_events sur les nouveaux pods : le message exact de l'erreur s'y trouve.

## Causes fréquentes
- **ImagePullBackOff / ErrImagePull** : l'image ou son tag n'existe pas, ou le registre refuse l'accès.
  Le message des événements nomme l'image complète : la citer telle quelle.
  Correctif : remettre un tag qui existe dans les valeurs du chart.
- **CreateContainerConfigError** : le conteneur référence un Secret, une ConfigMap ou une clé qui n'existe pas.
  Le message nomme l'objet manquant. Correctif : corriger la référence, ou créer l'objet.
- **Réplicas à zéro** : `replicas: 0` dans le déploiement. Aucun pod ne sert ; c'est une coupure réelle.
  Vérifier le changement Git qui l'a mis à zéro.
- **Pods jamais prêts** : la sonde de disponibilité échoue (mauvais port, mauvais chemin) ; les événements
  disent `Readiness probe failed`.
- **Pending** : le planificateur ne trouve pas de nœud (ressources demandées trop élevées, sélecteur de nœud
  impossible) ; les événements disent `FailedScheduling`.

## Les anciens pods servent-ils encore ?
4. Avec la stratégie RollingUpdate, les anciens pods restent tant que les nouveaux ne sont pas prêts.
   Si des pods de l'ancienne version sont `Running` et prêts, le service répond toujours : le dire
   clairement, et ne pas parler de coupure du service. L'impact est un déploiement qui n'avance pas.
5. Confirmer avec query_metrics ou search_logs que le service traite encore des requêtes.

## Trouver le changement
6. get_recent_changes : le changement qui a déclenché le rollout (tag, variable, référence) est en général
   le dernier commit qui touche ce service. Le citer comme preuve.

## Preuves attendues
- Le message d'erreur exact des événements (image, objet ou sonde).
- L'état des réplicas du déploiement.
- Le commit qui a introduit le changement, s'il existe.
