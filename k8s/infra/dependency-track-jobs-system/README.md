# dependency-track-jobs-system

Zone `egress`. The CronJobs that administer Dependency-Track (`../dependency-track-system/`, zone `edge`) and hold credentials:

- `config/`: creates the teams, their API keys and the settings through the REST API. Holds the admin password and may create Secrets in this namespace, `dependency-track-system`, `claude-system` and `cockpit-system` (Roles there).
- `retire/`: marks projects inactive when their image is gone and fails when an image has a `VulnerabilityReport` but no `SbomReport`. Reads both cluster-wide.
- `vex-export/`: opens a pull request with the VEX decisions and keeps its description current with a per-image table of added and removed statements (`scripts/vex-summary.sh`). Holds a GitHub token that External Secrets copies from `github-tokens-system`.

The namespace accepts no connections. The jobs call the api-server over the cluster network, and the VEX export reaches `github.com`. The VulnCheck token is copied from `dependency-track-system` (`config/external-secret-vulncheck.yaml`).
