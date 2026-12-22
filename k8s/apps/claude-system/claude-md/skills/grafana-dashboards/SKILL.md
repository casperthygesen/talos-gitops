---
name: grafana-dashboards
description: Write or change a Grafana dashboard in the homelab cluster. Use when asked to make, edit or fix a dashboard, panel or Grafana alert. Dashboards made in the Grafana UI or through the `grafana` MCP are lost on restart; the ones that last are ConfigMaps in Git.
---

# Grafana dashboards: iterate live, keep them in Git

Grafana has no volume, so anything saved through its UI or API (including the `grafana` MCP write tools) is gone at the next pod restart.
Dashboards that stay are ConfigMaps labelled `grafana_dashboard: "1"`, which the Grafana sidecar loads from every namespace. So: try it live, then commit it.

1. **Find the data first.** Check the metric and label names exist before drawing anything: query VMSingle (see the `cluster-alerts` skill for the URLs) or use the `grafana` MCP's datasource tools. Datasource uids: `prometheus` (VictoriaMetrics, default), `victorialogs`, `victoriatraces`, `victoriatraces-logsql`.
2. **Iterate live.** Create the dashboard with the `grafana` MCP (`update_dashboard`), open it and fix what is wrong. Put it in a folder called `claude-draft` so nobody mistakes it for a kept one. Use a fixed `uid` that is the final one.
3. **Export** the final JSON (`get_dashboard_by_uid`, take the `dashboard` object, set `id` to null, `editable` to false, no `version`).
4. **Commit it** in the owning app's directory (worktree and PR as for any change), through its `kustomization.yaml`:

   ```yaml
   configMapGenerator:
     - name: grafana-dashboard-<name>
       namespace: kube-prometheus-stack-system
       options:
         disableNameSuffixHash: true
         labels:
           grafana_dashboard: "1"
         annotations:
           # JSON with ${...} in it, not Flux variables: skip postBuild envsubst
           kustomize.toolkit.fluxcd.io/substitute: disabled
       files:
         - <name>.json=dashboards/<name>.json
   ```

   Grafana's own `${var}` and `$__rate_interval` strings are why the substitute annotation matters.
5. **Delete the draft** from `claude-draft` once the PR is up, and say in the PR that the live copy is temporary.

The MCP token has the Editor role: do not use it to change anything but dashboards, folders and alert rules you were asked about. Check the result in the cluster after Flux applied the PR (`kubectl -n kube-prometheus-stack-system get cm -l grafana_dashboard=1`).
