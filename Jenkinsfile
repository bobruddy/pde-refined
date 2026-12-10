// Multibranch pipeline for pde-refined. Agent label: education.
//
//   branch other than main -> test, image, deploy PREVIEW (:8093), refresh
//   main                   -> test, image + :latest, deploy UAT (:8092), refresh
//   production             -> Jenkinsfile.install (job pde-refined-install)
//
// All three live on docker09. Each has its own NFS directory under
// blackhole:/mnt/tank04/pde_data/pde-refined/. See scripts/docker09-refined.sh.
pipeline {
    agent { label 'education' }
    options {
        disableConcurrentBuilds(abortPrevious: true)
    }
    triggers {
        // Daily acquisition on UAT, when PDE posts a file. A feature branch has no timer.
        cron(env.BRANCH_NAME == 'main' ? 'H 6 * * *' : '')
    }
    stages {
        stage('test') {
            steps {
                sh '''
                    set -eu
                    python3 -m venv .venv
                    .venv/bin/pip install -e '.[dev]'
                    .venv/bin/pytest tests/ -q
                '''
            }
        }
        stage('image') {
            steps {
                sh '''
                    set -eu
                    tag=$(git rev-parse HEAD)
                    image="192.168.150.59:443/pde-refined:${tag}"
                    docker build -f Dockerfile.data --build-arg PDE_GIT_SHA="$tag" -t "$image" .
                    docker push "$image"
                    branch="${BRANCH_NAME:-${GIT_BRANCH:-}}"
                    branch="${branch#origin/}"
                    if [ "$branch" = "main" ]; then
                      docker tag "$image" "192.168.150.59:443/pde-refined:latest"
                      docker push "192.168.150.59:443/pde-refined:latest"
                    fi
                    echo "$tag" > .image-tag
                '''
            }
        }
        stage('deploy-uat') {
            when {
                branch 'main'
            }
            steps {
                sh '''
                    set -eu
                    chmod +x scripts/*.sh
                    scripts/docker09-refined.sh uat "$(cat .image-tag)"
                    scripts/refresh.sh uat
                '''
            }
        }
        stage('deploy-preview') {
            when {
                not { branch 'main' }
            }
            steps {
                sh '''
                    set -eu
                    chmod +x scripts/*.sh
                    scripts/docker09-refined.sh preview "$(cat .image-tag)"
                    scripts/refresh.sh preview
                '''
            }
        }
    }
}
