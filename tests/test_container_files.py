import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent


def test_dockerignore_keeps_secrets_data_and_state_out_of_the_build_context():
    lines = {
        line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines() if line.strip()
    }
    assert {".env", "data/", "mlruns/", ".git/", ".venv/"} <= lines


def test_dockerfile_runs_as_non_root_with_a_healthcheck_and_no_secrets():
    text = (ROOT / "Dockerfile").read_text()
    assert "USER app" in text and "HEALTHCHECK" in text
    assert "--locked" in text  # the install comes from uv.lock
    assert not re.search(r"(?im)^\s*(ENV|ARG)\s+\S*(PASSWORD|SECRET|TOKEN|API_?KEY)", text)
    assert "COPY .env" not in text and "COPY . " not in text


def test_compose_mounts_state_read_only_and_takes_credentials_from_env_file_only():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    svc = compose["services"]
    api, legacy_api, legacy_ui, capture = (
        svc[k] for k in ("api", "legacy-api", "legacy-ui", "capture")
    )
    # the Stage 6 network service starts by its name, and never beside another profile
    assert api["build"]["target"] == "serve" and api["profiles"] == ["api"]
    assert api["command"] == ["sh", "/app/serve_entry.sh"]
    entry = (ROOT / "scripts" / "serve_entry.sh").read_text()
    assert "--no-replay" in entry and "/app/data/sample/state_oot/state.sqlite" in entry
    assert "./data/sample:/app/data/sample:ro" in api["volumes"]
    assert "./data/interim:/app/data/interim:ro" in api["volumes"]
    # the two-route stack never starts by default
    assert legacy_api["profiles"] == ["legacy"] and legacy_ui["profiles"] == ["legacy"]
    assert "./data:/app/data:ro" in legacy_api["volumes"]
    assert "./mlruns:/app/mlruns:ro" in legacy_api["volumes"]
    assert all(p.startswith("127.0.0.1:") for s in (api, legacy_api, legacy_ui) for p in s["ports"])
    assert legacy_ui["environment"]["RAIL_API_URL"] == "http://legacy-api:8000"
    assert capture["profiles"] == ["capture"] and capture["env_file"][0]["path"] == ".env"
    for name in ("api", "legacy-api", "legacy-ui"):
        assert "env_file" not in svc[name]
    flat = (ROOT / "docker-compose.yml").read_text().lower()
    # a secret may only be named, never written
    assert "password" not in flat.replace(
        "rail_rdm_darwin_password: ${rail_rdm_darwin_password:-}", ""
    )
    assert "apikey" not in flat
