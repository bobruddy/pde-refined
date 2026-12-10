"""The deploy files stay consistent: ports, shares, and shell syntax."""

import re
import subprocess
from pathlib import Path

SCRIPTS = sorted(Path("scripts").glob("*.sh"))


def test_shell_scripts_parse() -> None:
    assert [p.name for p in SCRIPTS] == ["docker09-refined.sh", "refresh.sh"]
    for script in SCRIPTS:
        subprocess.run(["sh", "-n", str(script)], check=True)


def test_deploy_never_touches_the_website_pipeline() -> None:
    raw = "\n".join(p.read_text() for p in SCRIPTS) + Path("Jenkinsfile").read_text() + Path("Jenkinsfile.install").read_text()
    text = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith(("#", "//")))
    for forbidden in ("pde-data", "pdenumbers", "pde-nfs", "8090", "8091", "pde_refined"):
        assert forbidden not in text, forbidden
    # The only share path is a subdirectory of the website share.
    assert set(re.findall(r"/mnt/tank04/[A-Za-z0-9_/-]+", text)) == {"/mnt/tank04/pde_data/pde-refined"}


def test_each_environment_has_its_own_container_port_and_directory() -> None:
    deploy = Path("scripts/docker09-refined.sh").read_text()
    found = re.findall(r"(preview|uat|prod)\) name=(\S+); port=(\d+) ;;", deploy)
    assert found == [
        ("preview", "pde-refined-preview", "8093"),
        ("uat", "pde-refined", "8092"),
        ("prod", "pde-refined-prod", "8094"),
    ]
    refresh = Path("scripts/refresh.sh").read_text()
    assert re.findall(r"(preview|uat|prod)\) name=(\S+) ;;", refresh) == [
        ("preview", "pde-refined-preview"),
        ("uat", "pde-refined"),
        ("prod", "pde-refined-prod"),
    ]


def test_data_image_listens_on_the_uat_port() -> None:
    image = Path("Dockerfile.data").read_text()
    assert "PDE_DATA_PORT=8092" in image
    assert "EXPOSE 8092" in image


def test_jenkinsfiles_use_the_same_pipeline_shape_as_the_other_projects() -> None:
    main = Path("Jenkinsfile").read_text()
    assert "label 'education'" in main
    assert "branch 'main'" in main and "not { branch 'main' }" in main
    assert "docker09-refined.sh uat" in main and "docker09-refined.sh preview" in main
    assert "docker09-refined.sh prod" not in main
    install = Path("Jenkinsfile.install").read_text()
    assert "docker09-refined.sh prod" in install
    assert "'current'" in install  # the timer never installs a new image
