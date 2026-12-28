apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: otel-demo
  namespace: argocd
spec:
  project: default
  destination:
    server: https://kubernetes.default.svc
    namespace: otel-demo
  sources:
    - repoURL: https://open-telemetry.github.io/opentelemetry-helm-charts
      chart: opentelemetry-demo
      targetRevision: 0.43.1
      helm:
        valueFiles:
          - $values/otel-demo/values.yaml
        # Fault 09 needs replicas: "0", which the chart schema refuses
        # (and the chart silently ignores an integer 0).
        skipSchemaValidation: true
    - repoURL: ${GITOPS_REPO_URL}
      targetRevision: main
      ref: values
  # Faults 01 to 05 edit this ConfigMap: Argo CD must not overwrite it.
  ignoreDifferences:
    - kind: ConfigMap
      name: flagd-config
      jsonPointers: [/data]
  syncPolicy:
    automated:
      prune: true
    syncOptions:
      - CreateNamespace=true
      - RespectIgnoreDifferences=true
      # The agent-fixtures ConfigMap is too large for a client-side apply.
      - ServerSideApply=true
