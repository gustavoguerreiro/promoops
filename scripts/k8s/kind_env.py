"""Local Kubernetes environment for PromoOps (spec 6b): Kind cluster, local registry, images by digest,
the Secret from .env, Helm deploy, Argo CD and the local Git source.

    uv run python scripts/k8s/kind_env.py <command>

Commands: cluster, images, secrets, deploy, metrics-server, argocd, gitops, status, down.
Tool paths come from KIND, HELM, KUBECTL (default: on PATH). Nothing here talks to a remote registry or
cloud: images go to a registry container on this machine, and the only downloads are the pinned upstream
manifests of metrics-server and Argo CD.
"""

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
CLUSTER = "promoops"
REGISTRY_NAME, REGISTRY_PORT = "kind-registry", 5001
REGISTRY = f"localhost:{REGISTRY_PORT}"
NAMESPACE = "promoops-dev"
CHART = ROOT / "infrastructure" / "helm" / "promoops"
KIND_VALUES = CHART / "values-kind.yaml"
METRICS_SERVER = "https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.9.1/components.yaml"
# Upstream manifests are applied only if they match these checksums (review R6b-10).
METRICS_SERVER_SHA256 = "3c7f57cdbee0f57fb0259a150e8f6d6cb4f29d72d1aa5dce8803151dd6d4c2a1"
ARGOCD_SHA256 = "5c6cc5d6f5ceb096106c593680ef0b99c49e70a0186bc8cd6f8c8ea868025d5e"
ARGOCD_VERSION = "v3.6.6"
ARGOCD_MANIFEST = (
    f"https://raw.githubusercontent.com/argoproj/argo-cd/{ARGOCD_VERSION}/manifests/install.yaml"
)
GIT_DAEMON = "promoops-gitops"

KIND = os.environ.get("KIND", "kind")
HELM = os.environ.get("HELM", "helm")
KUBECTL = os.environ.get("KUBECTL", "kubectl")

# Local images: compose service (built by `docker compose build`) -> registry repository, values key.
IMAGES = {
    "app": ("promoops:local", "promoops"),
    "legacyErp": ("promoops-legacy-erp:local", "promoops-legacy-erp"),
    "carrierSim": ("promoops-carrier-sim:local", "promoops-carrier-sim"),
    "catalogSim": ("promoops-catalog-sim:local", "promoops-catalog-sim"),
    "web": ("promoops-web-kind:local", "promoops-web-kind"),
}
# Third-party images (PostgreSQL, Keycloak, Redis, SeaweedFS) are pulled by the node from their public
# registries: `kind load` cannot import multi-platform images from Docker Desktop's containerd store.


def run(*cmd: str, check: bool = True, capture: bool = False, stdin: str | None = None) -> str:
    print("+", " ".join(cmd), flush=True)
    out = subprocess.run(  # noqa: S603 - fixed tool invocations
        cmd,
        check=check,
        text=True,
        encoding="utf-8",
        input=stdin,
        stdout=subprocess.PIPE if capture else None,
    )
    return (out.stdout or "").strip()


def verified_manifest(url: str, sha256: str) -> str:
    """Download a pinned upstream manifest and refuse it unless it matches its checksum."""
    import hashlib
    import urllib.request

    with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 - fixed https URLs above
        body: bytes = resp.read()
    digest = hashlib.sha256(body).hexdigest()
    if digest != sha256:
        sys.exit(f"checksum mismatch for {url}: {digest}")
    return body.decode("utf-8")


def ok(*cmd: str) -> bool:
    return subprocess.run(cmd, capture_output=True, check=False).returncode == 0  # noqa: S603


# ---------------------------------------------------------------------------------------------- cluster


def cluster() -> None:
    if not ok("docker", "inspect", REGISTRY_NAME):
        run(
            "docker",
            "run",
            "-d",
            "--restart=always",
            "--name",
            REGISTRY_NAME,
            "-p",
            f"127.0.0.1:{REGISTRY_PORT}:5000",
            "registry:3.1.4",
        )
    if CLUSTER not in run(KIND, "get", "clusters", capture=True).split():
        run(
            KIND,
            "create",
            "cluster",
            "--config",
            str(ROOT / "infrastructure" / "kind" / "cluster.yaml"),
            "--wait",
            "120s",
        )
    # The node resolves localhost:5001 to the registry container on the kind network.
    node = f"{CLUSTER}-control-plane"
    hosts = f'[host."http://{REGISTRY_NAME}:5000"]\n'
    run("docker", "exec", node, "mkdir", "-p", f"/etc/containerd/certs.d/{REGISTRY}")
    run(
        "docker",
        "exec",
        "-i",
        node,
        "sh",
        "-c",
        f"cat > /etc/containerd/certs.d/{REGISTRY}/hosts.toml",
        stdin=hosts,
    )
    if not ok(
        "docker", "network", "inspect", "kind", "--format", "{{json .Containers}}"
    ) or REGISTRY_NAME not in run(
        "docker", "network", "inspect", "kind", "--format", "{{json .Containers}}", capture=True
    ):
        run("docker", "network", "connect", "kind", REGISTRY_NAME)


def metrics_server() -> None:
    run(KUBECTL, "apply", "-f", "-", stdin=verified_manifest(METRICS_SERVER, METRICS_SERVER_SHA256))
    # Kind's kubelets use self-signed serving certificates.
    patch = '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
    args = run(
        KUBECTL,
        "-n",
        "kube-system",
        "get",
        "deploy",
        "metrics-server",
        "-o",
        "jsonpath={.spec.template.spec.containers[0].args}",
        capture=True,
    )
    if "--kubelet-insecure-tls" not in args:
        run(KUBECTL, "-n", "kube-system", "patch", "deploy", "metrics-server", "--type=json", "-p", patch)


# ----------------------------------------------------------------------------------------------- images


def images() -> None:
    """Build, push to the local registry, and pin the digests in values-kind.yaml (the GitOps step a CI
    pipeline performs as a reviewed commit)."""
    run("docker", "compose", "build", "migrate", "legacy-erp", "carrier-sim", "catalog-sim")
    # The browser reaches the Kind API and Keycloak on their own host ports: a dashboard build for them.
    run(
        "docker",
        "build",
        "-t",
        "promoops-web-kind:local",
        "--build-arg",
        "API_URL=http://localhost:18000",
        "--build-arg",
        "OIDC_AUTHORITY=http://localhost:18180/realms/promoops",
        "--build-arg",
        "OIDC_ORIGIN=http://localhost:18180",
        str(ROOT / "web"),
    )
    text = KIND_VALUES.read_text(encoding="utf-8")
    for key, (local, repo) in IMAGES.items():
        target = f"{REGISTRY}/{repo}:dev"
        run("docker", "tag", local, target)
        pushed = run("docker", "push", target, capture=True)
        digest = re.search(r"digest: (sha256:[0-9a-f]{64})", pushed)
        if not digest:
            sys.exit(f"no digest reported for {target}")
        text, count = re.subn(
            rf"(  {key}:\s+\{{ repository: {re.escape(repo)},\s+digest: \")sha256:[0-9a-f]{{64}}",
            rf"\g<1>{digest.group(1)}",
            text,
        )
        if count != 1:  # never deploy a stale digest silently (review R6b-14)
            sys.exit(f"could not pin {key} in {KIND_VALUES.name}")
        print(f"{key}: {repo}@{digest.group(1)}")
    KIND_VALUES.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------------------------- secrets


def _env() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            key, value = line.removeprefix("export ").split("=", 1)
            values[key.strip()] = value.strip().strip("'\"")
    return values


SECRET_KEYS = [
    "POSTGRES_PASSWORD",
    "ERP_DB_PASSWORD",
    "ERP_SERVICE_PASSWORD",
    "CARRIER_API_KEY",
    "CATALOG_API_KEY",
    "STORAGE_ADMIN_ACCESS_KEY",
    "STORAGE_ADMIN_SECRET_KEY",
    "STORAGE_APP_ACCESS_KEY",
    "STORAGE_APP_SECRET_KEY",
    "KEYCLOAK_ADMIN_PASSWORD",
    "AGENT_CLIENT_SECRET",
    "DEMO_AGENT_CLIENT_SECRET",
    "DEMO_NOSCOPE_CLIENT_SECRET",
    "E2E_LOGIN_CLIENT_SECRET",
    "DEMO_USERS_PASSWORD",
]


def secret_manifest(env: dict[str, str]) -> dict[str, object]:
    missing = [k for k in SECRET_KEYS if not env.get(k)]
    if missing:
        sys.exit(f".env is missing {missing}: run `make bootstrap`")
    data = {k: env[k] for k in SECRET_KEYS}
    app_pw, erp_pw = quote(env["POSTGRES_PASSWORD"], safe=""), quote(env["ERP_DB_PASSWORD"], safe="")
    data["PROMOOPS_DATABASE_URL"] = f"postgresql+asyncpg://promoops:{app_pw}@postgres:5432/promoops"
    data["ERP_SIM_DATABASE_DSN"] = f"postgresql://erp:{erp_pw}@erp-db:5432/legacy_erp"
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {"name": "promoops-secrets", "labels": {"app.kubernetes.io/part-of": "promoops"}},
        "data": {k: base64.b64encode(v.encode()).decode() for k, v in sorted(data.items())},
    }


def secrets(namespace: str = NAMESPACE) -> None:
    """Applied from memory to the cluster: the Secret manifest is never written to disk."""
    if not ok(KUBECTL, "get", "namespace", namespace):
        run(KUBECTL, "create", "namespace", namespace)
    # Pod Security Admission enforces the restricted profile (review R6b-11).
    run(
        KUBECTL,
        "label",
        "--overwrite",
        "namespace",
        namespace,
        "pod-security.kubernetes.io/enforce=restricted",
        "pod-security.kubernetes.io/enforce-version=latest",
    )
    manifest = json.dumps(secret_manifest(_env()))
    # Server-side apply: no last-applied-configuration annotation with a copy of the data (review R6b-13).
    cmd = [KUBECTL, "-n", namespace, "apply", "--server-side", "--field-manager=promoops-secrets", "-f", "-"]
    subprocess.run(cmd, input=manifest, text=True, check=True)  # noqa: S603


# ----------------------------------------------------------------------------------------------- deploy


def deploy() -> None:
    if ok(KUBECTL, "-n", "argocd", "get", "application", "promoops-dev"):
        # Argo CD owns the release: a Helm install would fight its self-heal (review R6b-08).
        sys.exit("promoops-dev is managed by Argo CD: run `kind_env.py gitops` to sync the mirror instead")
    run(
        HELM,
        "upgrade",
        "--install",
        "promoops",
        str(CHART),
        "-n",
        NAMESPACE,
        "--create-namespace",
        "-f",
        str(KIND_VALUES),
        "--wait",
        "--timeout",
        "20m",
    )


def status() -> None:
    run(KUBECTL, "-n", NAMESPACE, "get", "deploy,jobs,pods", check=False)


# ------------------------------------------------------------------------------------------------ GitOps


def argocd() -> None:
    if not ok(KUBECTL, "get", "namespace", "argocd"):
        run(KUBECTL, "create", "namespace", "argocd")
    manifest = verified_manifest(ARGOCD_MANIFEST, ARGOCD_SHA256)
    run(KUBECTL, "apply", "-n", "argocd", "--server-side", "--force-conflicts", "-f", "-", stdin=manifest)
    run(KUBECTL, "-n", "argocd", "rollout", "status", "deploy/argocd-repo-server", "--timeout=300s")
    run(
        KUBECTL,
        "-n",
        "argocd",
        "rollout",
        "status",
        "statefulset/argocd-application-controller",
        "--timeout=300s",
    )
    # UI on 127.0.0.1:18443 (Kind port mapping 30443).
    patch = json.dumps(
        {
            "spec": {
                "type": "NodePort",
                "ports": [{"name": "https", "port": 443, "targetPort": 8080, "nodePort": 30443}],
            }
        }
    )
    run(KUBECTL, "-n", "argocd", "patch", "svc", "argocd-server", "-p", patch)


MIRROR = ROOT / ".gitops" / "repo"
SYNCED = ["infrastructure/helm/promoops", "infrastructure/gitops"]


def _git(*args: str, capture: bool = False) -> str:
    return run("git", "-C", str(MIRROR), *args, capture=capture)


def _sync_mirror(message: str) -> None:
    """Copy the chart and the GitOps manifests from the working tree into the mirror and commit them. The
    mirror (git-ignored) stands in for the remote: demo commits never touch the project's own history."""
    import shutil

    if not (MIRROR / ".git").exists():
        MIRROR.mkdir(parents=True, exist_ok=True)
        run("git", "init", "-q", "-b", "main", str(MIRROR))
        for key in ("user.name", "user.email"):  # the repository owner's identity, as in the real repo
            value = run("git", "-C", str(ROOT), "config", key, capture=True)
            _git("config", key, value)
    for rel in SYNCED:
        target = MIRROR / rel
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(ROOT / rel, target)
    _git("add", "-A")
    if _git("status", "--porcelain", capture=True):
        _git("commit", "-q", "-m", message)


def _app(field: str) -> str:
    return run(
        KUBECTL,
        "-n",
        "argocd",
        "get",
        "application",
        "promoops-dev",
        "-o",
        f"jsonpath={field}",
        capture=True,
        check=False,
    )


def _refresh() -> None:
    run(
        KUBECTL,
        "-n",
        "argocd",
        "annotate",
        "application",
        "promoops-dev",
        "argocd.argoproj.io/refresh=hard",
        "--overwrite",
    )


def _wait(predicate: object, what: str, timeout: float = 900) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not predicate():  # type: ignore[operator]
        if time.monotonic() > deadline:
            sys.exit(f"timed out waiting for {what}")
        time.sleep(10)
    print(f"ok: {what}", flush=True)


def _synced_healthy() -> bool:
    return _app("{.status.sync.status}") == "Synced" and _app("{.status.health.status}") == "Healthy"


def gitops() -> None:
    """Argo CD takes over promoops-dev from the Git mirror. The first time, the Helm release is uninstalled
    and Argo CD re-creates it: a short outage, not an in-place adoption. PVCs (keep) and the Secret survive.
    Later runs only commit a new snapshot to the mirror and refresh."""
    _sync_mirror("Sync the chart and GitOps manifests from the working tree")
    if ok("docker", "inspect", GIT_DAEMON):
        run("docker", "rm", "-f", GIT_DAEMON)
    run(
        "docker",
        "run",
        "-d",
        "--name",
        GIT_DAEMON,
        "--network",
        "kind",
        "--restart=always",
        "-v",
        f"{MIRROR / '.git'}:/srv/promoops.git:ro",
        "alpine:3.25.0@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc",
        "sh",
        "-c",
        # git-daemon is its own Alpine package; the repository is mounted read-only from another owner.
        "apk add --no-cache git-daemon >/dev/null && git config --global --add safe.directory '*' && "
        "exec git daemon --reuseaddr --export-all --base-path=/srv --informative-errors /srv",
    )
    managed = ok(KUBECTL, "-n", "argocd", "get", "application", "promoops-dev")
    if ok(HELM, "-n", NAMESPACE, "status", "promoops") and not managed:
        run(HELM, "-n", NAMESPACE, "uninstall", "promoops", "--wait")
    run(KUBECTL, "apply", "-f", str(ROOT / "infrastructure" / "gitops" / "project.yaml"))
    run(KUBECTL, "apply", "-f", str(ROOT / "infrastructure" / "gitops" / "applications.yaml"))
    if managed:
        _refresh()
    head = _git("rev-parse", "HEAD", capture=True)
    # The mirror's HEAD specifically: the previous revision can still read "Synced" for a while.
    _wait(
        lambda: _app("{.status.sync.revision}") == head and _synced_healthy(),
        f"promoops-dev at {head[:8]}, Synced and Healthy",
    )


def _web_ready() -> int:
    out = run(
        KUBECTL,
        "-n",
        NAMESPACE,
        "get",
        "deploy",
        "web",
        "-o",
        "jsonpath={.status.readyReplicas}",
        capture=True,
        check=False,
    )
    return int(out or 0)


def gitops_demo() -> None:
    """A change and its rollback, both commits Argo CD reconciles: scale the dashboard to 2, then revert."""
    values = MIRROR / "infrastructure" / "helm" / "promoops" / "values-kind.yaml"
    text = values.read_text(encoding="utf-8")
    if "web: { nodePort: 30518 }" not in text:
        sys.exit("unexpected values-kind.yaml in the mirror; run `kind_env.py gitops` first")
    values.write_text(
        text.replace("web: { nodePort: 30518 }", "web: { nodePort: 30518, replicas: 2 }"), encoding="utf-8"
    )
    _git("commit", "-q", "-am", "Scale the dashboard to two replicas")
    change = _git("rev-parse", "HEAD", capture=True)
    _refresh()
    _wait(
        lambda: _app("{.status.sync.revision}") == change and _web_ready() == 2,
        f"{change[:8]} reconciled: 2 dashboard pods",
    )
    _git("revert", "--no-edit", "HEAD")
    rollback = _git("rev-parse", "HEAD", capture=True)
    _refresh()
    _wait(
        lambda: _app("{.status.sync.revision}") == rollback and _web_ready() == 1,
        f"rollback {rollback[:8]} reconciled: 1 dashboard pod",
    )
    _wait(_synced_healthy, "promoops-dev Synced and Healthy after the rollback")
    print(_app('{range .status.history[*]}{.id} {.revision} {.deployedAt}{"\\n"}{end}'))


def down() -> None:
    run(KIND, "delete", "cluster", "--name", CLUSTER, check=False)
    for name in (GIT_DAEMON, REGISTRY_NAME):
        run("docker", "rm", "-f", name, check=False)


COMMANDS = {
    "cluster": cluster,
    "metrics-server": metrics_server,
    "images": images,
    "secrets": secrets,
    "deploy": deploy,
    "status": status,
    "argocd": argocd,
    "gitops": gitops,
    "gitops-demo": gitops_demo,
    "down": down,
}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(f"usage: kind_env.py {{{','.join(COMMANDS)}}}")
    COMMANDS[sys.argv[1]]()
