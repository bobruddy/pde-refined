# pde-refined deployment

The data service runs in Docker on `docker09`, built by Jenkins on the `education` agent. It serves refined parquet, a table browser, `/sources/<table>.zip` for the original workbooks of that table (the feeder workbooks for `school`, `account`, `revenue_account`, and `chart_description`; `grade` has none), a status page, and the downloadable `pde.duckdb`. Nothing else under `data/raw` is served. The website (`bobruddy/pa_education_data`) has its own container `pde-data` on :8091. Nothing here starts, stops, or reads it.

## Three environments

| | Preview (any branch but `main`) | UAT (`main`) | Production (promote) |
| --- | --- | --- | --- |
| Jenkins | multibranch pipeline, `Jenkinsfile` | same pipeline, `main` | job `pde-refined-install`, `Jenkinsfile.install` |
| Container | `pde-refined-preview` | `pde-refined` | `pde-refined-prod` |
| Port | 8093 | 8092 | 8094 |
| NFS directory | `…/pde-refined/preview` | `…/pde-refined/uat` | `…/pde-refined/prod` |
| Docker volume | `pde-refined-preview-data` | `pde-refined-uat-data` | `pde-refined-prod-data` |
| Image | `192.168.150.59:443/pde-refined:<sha>` | `:<sha>` and `:latest` | `uat` (default), `latest`, or `<sha>` |

`…` is `blackhole:/mnt/tank04/pde_data`. Each container mounts `…/pde-refined/<preview|uat|prod>` at `/var/pde`. That tree is its own share under the website's `pde_data`. The website container never reads `pde-refined/`, and these scripts never write outside it. If `pde-refined/` is missing, the mount fails and the deploy stops.

Each environment holds its own `raw/`, `extract/`, `refined/`, `download/`, and `status/`. A first run downloads every catalog file from PDE. A later run keeps the cache.

```text
push to a feature branch
  -> Jenkins: pytest, image, deploy preview :8093, refine / personnel / check / smoke

merge to main
  -> Jenkins: pytest, image + :latest, deploy UAT :8092, refine / personnel / check / smoke
  -> daily timer on main (H 6): the same, so a new PDE file is picked up

promote (manual)
  -> Jenkins job pde-refined-install, tag=uat
  -> deploy production :8094, refine / personnel / check / smoke
  -> daily timer (H 7): refresh with the image that is running; it never installs a new one
```

## URLs

Each container sets `PDE_PARQUET_URL` to `http://192.168.10.116:<port>/refined`. That is where `/pde.duckdb` views read parquet.

| | Status | Parquet | DuckDB download |
| --- | --- | --- | --- |
| Preview | `http://192.168.10.116:8093/` | `…:8093/refined/` | `…:8093/pde.duckdb` |
| UAT | `http://192.168.10.116:8092/` | `…:8092/refined/` | `…:8092/pde.duckdb` |
| Production | `http://192.168.10.116:8094/` | `…:8094/refined/` | `…:8094/pde.duckdb` |

To move production to another host later, run the deploy with `PDE_PUBLIC_BASE=http://<host>` so the baked `PDE_PARQUET_URL` names the new address, and add a script like `scripts/docker09-refined.sh` for that host.

## Scripts

```bash
scripts/docker09-refined.sh uat <40-char sha>     # UAT
scripts/docker09-refined.sh preview <40-char sha> # preview
scripts/docker09-refined.sh prod uat              # production, same image as UAT
scripts/docker09-refined.sh prod <40-char sha>
scripts/docker09-refined.sh prod latest
scripts/docker09-refined.sh prod current          # deploy nothing, check it is running
scripts/refresh.sh <preview|uat|prod>             # refine, personnel, check, smoke
```

`refresh.sh` ends with `python -m pa_edu.smoke`, which downloads `/pde.duckdb` through the service's own URL and queries it. A deploy is not finished until that passes.

## Jenkins items

Both exist on the Jenkins controller (created through its HTTP API on 2026-12-10). The job settings live in Jenkins, not in git. Copies of what was posted are in `operations/jenkins/`.

1. **`pde-refined`**: Multibranch Pipeline, git source `https://github.com/bobruddy/pde-refined.git` (public, no credential), branch discovery, script path `Jenkinsfile`, polled about every 2 minutes. Same shape as `agimba-crm-mb`.
2. **`pde-refined-install`**: Pipeline from SCM, same repository, branch `*/main`, script path `Jenkinsfile.install`, string parameter `tag` (default `uat`). The daily timer is declared in the Jenkinsfile.

To recreate one, POST the XML to `<jenkins>/createItem?name=<job>` with a crumb from `/crumbIssuer`.

First runs, 2026-12-10: `pde-refined` `main` #1 (UAT), a throwaway branch (preview), and `pde-refined-install` #1 with `tag=uat` (production) all passed pytest, deploy, refine, personnel, check, and the smoke test.

## Moving production to `elm` later

Production is the only environment that may move. Add `scripts/elm-refined.sh`, keep preview and UAT on docker09, and set `PDE_PUBLIC_BASE` for the new address. Do not change the UAT or preview ports.

## Checks after a deploy

From `docker09` (it has no `curl`; probe inside the container):

```bash
ssh docker09 docker exec pde-refined python -m pa_edu.smoke
ssh docker09 docker inspect -f '{{range .Mounts}}{{.Name}} {{.Source}}{{"\n"}}{{end}}' pde-refined
ssh docker09 docker exec pde-refined python -c "import json,urllib.request as u; print(json.load(u.urlopen('http://127.0.0.1:8092/status.json')))"
```

The website still answers: `http://192.168.10.116:8091/` and `http://192.168.10.116:8090/` are unchanged by any of the above.
