---
name: memoire
description: Pods tués pour manque de mémoire (OOMKilled), redémarrages en boucle, consommation mémoire proche de la limite.
---
# Mémoire : OOMKilled et redémarrages

## Confirmer le symptôme
1. get_resources sur les pods du service : regarder `restarts`, l'état du conteneur et la dernière raison de
   terminaison. `OOMKilled` (code 137) dit que le noyau a tué le conteneur pour dépassement de sa limite mémoire.
2. get_events sur le pod ou le déploiement : chercher `BackOff`, `Killing`, `OOMKilling`.
3. Noter la limite mémoire du conteneur (`resources.limits.memory`) dans le détail du déploiement.

## Comparer la limite et la consommation
4. query_metrics sur la mémoire du conteneur, par exemple
   `container_memory_working_set_bytes{namespace="<ns>", container="<conteneur>"}`
   sur la dernière heure, puis la comparer à la limite.
5. Si la consommation touche la limite juste avant chaque redémarrage, la limite est la cause immédiate.

## Limite trop basse ou fuite ?
- **Limite trop basse** : la consommation monte vite au démarrage puis reste stable, au niveau de la limite
  ou juste au-dessus. Le service a besoin de plus de mémoire qu'on ne lui en donne.
  Correctif : relever la limite (et la demande) dans les valeurs du chart.
- **Fuite** : la consommation croît régulièrement au fil du temps, sans palier, jusqu'à la limite ; après le
  redémarrage, elle repart de bas et recommence. Relever la limite ne fait que retarder la panne.
  Correctif : dans le code ou la configuration du service ; dans Git, seulement un contournement.

## Vérifier un changement récent
6. get_recent_changes : une limite modifiée, une nouvelle version d'image ou une option du service changée
   juste avant le début des redémarrages est le meilleur suspect.

## À ne pas confondre
- Un redémarrage dû à une sonde de vivacité en échec n'est pas un OOMKilled : la raison est `Error` ou
  `Completed`, et les événements parlent de `Liveness probe failed`.
- Un nœud en manque de mémoire évince des pods (`Evicted`) : c'est une pression du nœud, pas la limite du pod.

## Preuves attendues
- La raison `OOMKilled` copiée depuis get_resources.
- La limite mémoire et la consommation observée (valeurs de query_metrics).
- Le changement Git qui l'explique, s'il existe.
